"""Unit tests for src.llm.client (mocked HTTP, no network)."""
from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from unittest.mock import patch

from src.llm.client import (
    LLMUnavailableError,
    ProviderError,
    available_providers,
    chat_completion,
    clear_provider_failures_for_tests,
    llm_ready,
    mask_payment_data,
)

_FULL_ENV = {
    "OPENROUTER_API_KEY": "or-test-key-xyz",
    "RETURNS_DESK_FAST_MODEL": "openrouter/fast",
    "RETURNS_DESK_HEAVY_MODEL": "openrouter/heavy",
    "GEMINI_API_KEY": "gemini-test-key-abc",
    "GEMINI_FAST_MODEL": "gemini-fast",
    "GEMINI_HEAVY_MODEL": "gemini-heavy",
}


def _ok_body(
    *,
    text: str | None = "hello",
    tool_calls: list | None = None,
    usage: dict | None = None,
    cost: float | None = None,
) -> bytes:
    msg: dict = {"role": "assistant", "content": text}
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    u = usage or {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}
    if cost is not None:
        u = {**u, "total_cost": cost}
    payload = {"choices": [{"message": msg, "finish_reason": "stop"}], "usage": u}
    return json.dumps(payload).encode("utf-8")


class LLMClientTestCase(unittest.TestCase):
    def setUp(self) -> None:
        clear_provider_failures_for_tests()
        self.env_patch = patch.dict(os.environ, _FULL_ENV, clear=True)
        self.env_patch.start()

    def tearDown(self) -> None:
        self.env_patch.stop()
        clear_provider_failures_for_tests()

    def test_llm_ready_requires_keys_and_models(self) -> None:
        self.assertTrue(llm_ready())
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "k"}, clear=True):
            self.assertFalse(llm_ready())
        with patch.dict(os.environ, _FULL_ENV, clear=True):
            env = dict(_FULL_ENV)
            del env["GEMINI_FAST_MODEL"]
            with patch.dict(os.environ, env, clear=True):
                self.assertTrue(llm_ready())  # openrouter still complete
                self.assertEqual(available_providers(), ["openrouter"])

    def test_mask_payment_data_keeps_email_masks_card(self) -> None:
        text = "Email olivia@example.com card 4111 1111 1111 1111 post 3000"
        masked = mask_payment_data(text)
        self.assertIn("olivia@example.com", masked)
        self.assertIn("3000", masked)
        self.assertNotIn("4111 1111 1111 1111", masked)
        self.assertIn("[CARD_REDACTED]", masked)

    def test_openrouter_success(self) -> None:
        def fake_open(req, timeout=0):
            self.assertIn("openrouter.ai", req.full_url)
            self.assertEqual(req.get_header("Authorization"), "Bearer or-test-key-xyz")
            return io.BytesIO(_ok_body(text="from or", cost=0.001))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            result = chat_completion([{"role": "user", "content": "Hi"}], provider="openrouter")

        self.assertEqual(result.provider, "openrouter")
        self.assertEqual(result.text, "from or")
        self.assertEqual(result.model, "openrouter/fast")
        self.assertEqual(result.cost_usd, 0.001)
        self.assertEqual(result.assistant_message.get("content"), "from or")

    def test_gemini_success_openai_endpoint(self) -> None:
        def fake_open(req, timeout=0):
            self.assertIn("generativelanguage.googleapis.com/v1beta/openai/chat/completions", req.full_url)
            return io.BytesIO(_ok_body(text="from gemini"))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            result = chat_completion([{"role": "user", "content": "Hi"}], provider="gemini")

        self.assertEqual(result.provider, "gemini")
        self.assertEqual(result.text, "from gemini")
        self.assertEqual(result.model, "gemini-fast")

    def test_tool_calls_parsed_to_objects(self) -> None:
        tcs = [{
            "id": "call_1",
            "type": "function",
            "function": {"name": "lookup_order", "arguments": '{"order_id":"HL-10001"}'},
        }]

        def fake_open(req, timeout=0):
            return io.BytesIO(_ok_body(text=None, tool_calls=tcs))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            result = chat_completion([{"role": "user", "content": "Hi"}], provider="openrouter")

        self.assertEqual(len(result.tool_calls), 1)
        self.assertEqual(result.tool_calls[0]["name"], "lookup_order")
        self.assertEqual(result.tool_calls[0]["arguments"], {"order_id": "HL-10001"})

    def test_failover_openrouter_to_gemini(self) -> None:
        calls: list[str] = []

        def fake_open(req, timeout=0):
            url = req.full_url
            calls.append(url)
            if "openrouter.ai" in url:
                raise urllib.error.HTTPError(url, 503, "down", hdrs=None, fp=io.BytesIO(b"{}"))
            return io.BytesIO(_ok_body(text="backup"))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            result = chat_completion([{"role": "user", "content": "Hi"}])

        self.assertEqual(result.provider, "gemini")
        self.assertEqual(len(calls), 2)

    def test_cooldown_skips_then_recovers(self) -> None:
        clock = {"t": 1_000.0}

        def mono() -> float:
            return clock["t"]

        def fail_or(_req, timeout=0):
            url = _req.full_url
            if "openrouter.ai" in url:
                raise urllib.error.HTTPError(url, 429, "rl", hdrs=None, fp=io.BytesIO(b"{}"))
            return io.BytesIO(_ok_body())

        with patch("src.llm.client.time.monotonic", side_effect=mono):
            with patch("urllib.request.urlopen", side_effect=fail_or):
                with self.assertRaises(ProviderError):
                    chat_completion([{"role": "user", "content": "x"}], provider="openrouter")

            self.assertEqual(available_providers(), ["gemini"])
            clock["t"] = 1_061.0
            self.assertEqual(available_providers(), ["openrouter", "gemini"])

    def test_provider_errors_never_leak_secrets(self) -> None:
        secret = _FULL_ENV["OPENROUTER_API_KEY"]

        def fake_open(_req, timeout=0):
            raise TimeoutError("timed out")

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        err = ctx.exception
        self.assertNotIn(secret, str(err))
        self.assertNotIn(secret, repr(err))

    def test_http_status_errors(self) -> None:
        for status, category in (
            (400, "bad_request"),
            (401, "unauthorized"),
            (402, "payment_required"),
            (403, "forbidden"),
            (404, "not_found"),
            (408, "timeout"),
            (413, "payload_too_large"),
            (429, "rate_limited"),
            (502, "server_error"),
        ):
            with self.subTest(status=status):
                clear_provider_failures_for_tests()
                def fake_open(req, timeout=0):
                    url = req.full_url
                    raise urllib.error.HTTPError(url, status, "err", hdrs=None, fp=io.BytesIO(b"{}"))

                with patch("urllib.request.urlopen", side_effect=fake_open):
                    with self.assertRaises(ProviderError) as ctx:
                        chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
                self.assertEqual(ctx.exception.status, status)
                self.assertEqual(ctx.exception.category, category)

    def test_timeout_error(self) -> None:
        with patch("urllib.request.urlopen", side_effect=TimeoutError()):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        self.assertEqual(ctx.exception.category, "timeout")

    def test_invalid_json_body(self) -> None:
        def fake_open(_req, timeout=0):
            return io.BytesIO(b"not-json")

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        self.assertEqual(ctx.exception.category, "invalid_json")

    def test_error_in_200_body(self) -> None:
        body = json.dumps({"error": {"code": 402, "message": "needs credits"}}).encode()

        def fake_open(_req, timeout=0):
            return io.BytesIO(body)

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        self.assertEqual(ctx.exception.category, "payment_required")

    def test_finish_reason_error(self) -> None:
        body = json.dumps({
            "choices": [{"message": {"content": "partial"}, "finish_reason": "error"}],
        }).encode()

        def fake_open(_req, timeout=0):
            return io.BytesIO(body)

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        self.assertEqual(ctx.exception.category, "finish_error")

    def test_no_choices(self) -> None:
        def fake_open(_req, timeout=0):
            return io.BytesIO(json.dumps({"choices": []}).encode())

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        self.assertEqual(ctx.exception.category, "no_choices")

    def test_empty_completion(self) -> None:
        def fake_open(_req, timeout=0):
            return io.BytesIO(_ok_body(text=None, tool_calls=[]))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        self.assertEqual(ctx.exception.category, "empty_completion")

    def test_invalid_tool_arguments_not_object(self) -> None:
        tcs = [{
            "id": "c1",
            "type": "function",
            "function": {"name": "f", "arguments": "[1,2]"},
        }]

        def fake_open(_req, timeout=0):
            return io.BytesIO(_ok_body(text=None, tool_calls=tcs))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(ProviderError) as ctx:
                chat_completion([{"role": "user", "content": "x"}], provider="openrouter")
        self.assertEqual(ctx.exception.category, "invalid_tool_arguments")

    def test_no_providers_raises_unavailable(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(llm_ready())
            with self.assertRaises(LLMUnavailableError):
                available_providers()


if __name__ == "__main__":
    unittest.main()