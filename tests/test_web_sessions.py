"""HTTP session leases, rate limits, and API safety (M4)."""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from http.client import HTTPConnection
from unittest.mock import patch

from web.app import MAX_BODY_BYTES, ReturnsDeskHandler, STORE, ThreadingHTTPServer

_LLM_ENV_KEYS = (
    "OPENROUTER_API_KEY",
    "RETURNS_DESK_FAST_MODEL",
    "RETURNS_DESK_HEAVY_MODEL",
    "GEMINI_API_KEY",
    "GEMINI_FAST_MODEL",
    "GEMINI_HEAVY_MODEL",
)


def _server(*, strip_llm_keys: bool = False):
    os.environ["RETURNS_DESK_QUIET"] = "1"
    os.environ.pop("RENDER", None)
    if strip_llm_keys:
        for key in _LLM_ENV_KEYS:
            os.environ.pop(key, None)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ReturnsDeskHandler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, port


def _post(port: int, path: str, payload: dict, extra_headers: dict | None = None) -> tuple[int, dict, dict]:
    conn = HTTPConnection("127.0.0.1", port, timeout=30)
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    if extra_headers:
        headers.update(extra_headers)
    conn.request("POST", path, body=body, headers=headers)
    res = conn.getresponse()
    raw = res.read()
    hdrs = {k: v for k, v in res.getheaders()}
    conn.close()
    try:
        data = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        data = {}
    return res.status, data, hdrs


def _get(port: int, path: str) -> tuple[int, dict]:
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request("GET", path)
    res = conn.getresponse()
    raw = res.read()
    conn.close()
    return res.status, json.loads(raw.decode("utf-8"))


class WebSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.port = _server(strip_llm_keys=False)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_health_deterministic_without_keys(self):
        httpd, port = _server(strip_llm_keys=True)
        try:
            st, data = _get(port, "/api/health")
            self.assertEqual(st, 200)
            self.assertTrue(data.get("ok"))
            self.assertEqual(data.get("mode"), "deterministic")
        finally:
            httpd.shutdown()

    def test_unknown_session_id_sets_reset(self):
        st, data, _ = _post(
            self.port,
            "/api/chat",
            {"session_id": "deadbeef" * 4, "message": "Hi", "client_message_id": "m1"},
        )
        self.assertEqual(st, 200)
        self.assertTrue(data.get("session_reset"))
        self.assertNotEqual(data["session_id"], "deadbeef" * 4)

    def test_parallel_turn_409(self):
        STORE.purge_all("test_setup")
        started = threading.Event()
        release = threading.Event()
        held_sid: list[str] = []

        def slow_turn(entry, message, session_id):
            held_sid.append(session_id)
            started.set()
            release.wait(timeout=10)
            return entry.desk.handle_turn(entry.session, message)

        with patch("web.app._run_turn", side_effect=slow_turn):

            def first():
                _post(
                    self.port,
                    "/api/chat",
                    {"message": "Hello there", "client_message_id": "p1"},
                )

            t = threading.Thread(target=first)
            t.start()
            self.assertTrue(started.wait(5), "first turn did not start")
            self.assertTrue(held_sid)
            sid = held_sid[0]
            time.sleep(0.05)
            st2, data2, _ = _post(
                self.port,
                "/api/chat",
                {"session_id": sid, "message": "Second", "client_message_id": "p2"},
            )
            self.assertEqual(st2, 409)
            self.assertEqual(data2.get("error"), "turn_in_progress")
            release.set()
            t.join(timeout=10)

    def test_idempotent_client_message_id(self):
        st, data1, _ = _post(
            self.port,
            "/api/chat",
            {"message": "I need help with a return", "client_message_id": "idem-1"},
        )
        self.assertEqual(st, 200)
        sid = data1["session_id"]
        tc1 = data1.get("trace", {}).get("turn")
        st2, data2, _ = _post(
            self.port,
            "/api/chat",
            {"session_id": sid, "message": "I need help with a return", "client_message_id": "idem-1"},
        )
        self.assertEqual(st2, 200)
        self.assertEqual(data2["reply"], data1["reply"])
        self.assertEqual(data2.get("trace", {}).get("turn"), tc1)

    def test_body_too_large_413(self):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(
            "POST",
            "/api/chat",
            body=b"x" * (MAX_BODY_BYTES + 1),
            headers={"Content-Type": "application/json", "Content-Length": str(MAX_BODY_BYTES + 1)},
        )
        res = conn.getresponse()
        self.assertEqual(res.status, 413)
        conn.close()

    def test_rate_limit_429(self):
        import web.app as app_mod

        orig = app_mod.RATE_LIMITER
        app_mod.RATE_LIMITER = type(orig)(limit=3, window_s=60.0)
        try:
            for _ in range(3):
                st, _, _ = _post(self.port, "/api/reset", {})
                self.assertIn(st, (200, 503))
            st, data, hdrs = _post(self.port, "/api/reset", {})
            self.assertEqual(st, 429)
            self.assertEqual(data.get("error"), "rate_limited")
            self.assertIn("Retry-After", hdrs)
        finally:
            app_mod.RATE_LIMITER = orig

    def test_feedback_unknown_session_404(self):
        st, data, _ = _post(
            self.port,
            "/api/feedback",
            {"session_id": "f" * 32, "rating": "up"},
        )
        self.assertEqual(st, 404)
        self.assertEqual(data.get("error"), "session_not_found")

    def test_exception_returns_safe_json(self):
        with patch("web.app._run_turn", side_effect=RuntimeError("boom")):
            st, data, _ = _post(
                self.port,
                "/api/chat",
                {"message": "trigger error", "client_message_id": "err-1"},
            )
        self.assertEqual(st, 500)
        self.assertEqual(data.get("error"), "temporary_problem")
        blob = json.dumps(data)
        self.assertNotIn("OPENROUTER", blob.upper())
        self.assertNotIn("GEMINI", blob.upper())
        self.assertNotIn("boom", blob)

    def test_no_draft_before_output_in_chat_trace(self):
        st, data, _ = _post(
            self.port,
            "/api/chat",
            {
                "message": "Hi, return HL-10001 olivia.martin@example.com changed mind",
                "client_message_id": "trace-1",
            },
        )
        self.assertEqual(st, 200)
        blob = json.dumps(data)
        self.assertNotIn("draft_before_output_guardrail", blob)

    def test_purge_after_turn_removes_idle(self):
        release = threading.Event()

        def slow_turn(entry, message, session_id):
            release.wait(timeout=5)
            return entry.desk.handle_turn(entry.session, message)

        with patch("web.app._run_turn", side_effect=slow_turn):
            st, data, _ = _post(
                self.port,
                "/api/chat",
                {"message": "slow purge test", "client_message_id": "purge-1"},
            )
            self.assertEqual(st, 200)
            sid = data["session_id"]
            STORE.purge_all("test")
            release.set()
            time.sleep(0.05)
        with STORE._lock:
            self.assertNotIn(sid, STORE._sessions)

    def test_session_cap_eviction(self):
        import web.app as app_mod

        STORE.purge_all("test_setup")
        old_max = app_mod.MAX_SESSIONS
        app_mod.MAX_SESSIONS = 2
        try:
            st1, d1, _ = _post(self.port, "/api/chat", {"message": "one", "client_message_id": "c1"})
            st2, d2, _ = _post(self.port, "/api/chat", {"message": "two", "client_message_id": "c2"})
            self.assertEqual(st1, 200)
            self.assertEqual(st2, 200)
            st3, _, _ = _post(self.port, "/api/chat", {"message": "three", "client_message_id": "c3"})
            self.assertEqual(st3, 200)
        finally:
            app_mod.MAX_SESSIONS = old_max

    def test_token_cap_forces_fallback_responder(self):
        import web.app as app_mod

        st, data, _ = _post(
            self.port,
            "/api/chat",
            {"message": "Hello", "client_message_id": "tok-1"},
        )
        sid = data["session_id"]
        with app_mod.TOKEN_CAPS._lock:
            app_mod.TOKEN_CAPS._per_session[sid] = app_mod.TOKEN_CAPS._session_cap
        st2, data2, _ = _post(
            self.port,
            "/api/chat",
            {"session_id": sid, "message": "Another", "client_message_id": "tok-2"},
        )
        self.assertEqual(st2, 200)
        self.assertEqual(data2.get("trace", {}).get("responder"), "fallback")


if __name__ == "__main__":
    unittest.main()