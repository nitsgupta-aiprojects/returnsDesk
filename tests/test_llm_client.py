"""Unit tests for src.llm.client (mocked HTTP)."""
from __future__ import annotations

import io
import json
import unittest
import urllib.error
from unittest.mock import patch

from src.llm.client import LLMClient, LLMUnavailableError, _sanitize_messages


def _openrouter_body(text: str = "ok") -> bytes:
    payload = {
        "choices": [{"message": {"content": text, "tool_calls": []}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
    }
    return json.dumps(payload).encode("utf-8")


def _gemini_body(text: str = "backup ok") -> bytes:
    payload = {
        "candidates": [{"content": {"parts": [{"text": text}]}}],
        "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 2, "totalTokenCount": 3},
    }
    return json.dumps(payload).encode("utf-8")


class TestSanitizeMessages(unittest.TestCase):
    def test_email_redacted_in_outbound_content(self) -> None:
        msgs = [{"role": "user", "content": "My email is grace.wright@example.com"}]
        out = _sanitize_messages(msgs)
        self.assertIn("[EMAIL_REDACTED]", out[0]["content"])
        self.assertNotIn("grace.wright@example.com", out[0]["content"])


class TestLLMClient(unittest.TestCase):
    def test_openrouter_success(self) -> None:
        client = LLMClient(openrouter_key="sk-or-test-key", gemini_key="")

        def fake_open(req, timeout=0):
            self.assertEqual(req.get_header("Authorization"), "Bearer sk-or-test-key")
            return io.BytesIO(_openrouter_body("hello"))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            resp = client.complete([{"role": "user", "content": "Hi"}], model="google/gemini-2.0-flash-001")

        self.assertEqual(resp.provider, "openrouter")
        self.assertEqual(resp.text, "hello")
        self.assertFalse(resp.fallback_used)
        self.assertEqual(resp.usage["total_tokens"], 3)

    def test_openrouter_429_failover_to_gemini(self) -> None:
        client = LLMClient(openrouter_key="sk-or-primary", gemini_key="gemini-secret-key")
        calls: list[str] = []

        def fake_open(req, timeout=0):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            calls.append(url)
            if "openrouter.ai" in url:
                raise urllib.error.HTTPError(url, 429, "rate", hdrs=None, fp=io.BytesIO(b"{}"))
            if "generativelanguage.googleapis.com" in url:
                self.assertNotIn("sk-or-primary", url)
                return io.BytesIO(_gemini_body("from gemini"))
            raise AssertionError(f"unexpected url {url}")

        with patch("urllib.request.urlopen", side_effect=fake_open):
            resp = client.complete([{"role": "user", "content": "Hi"}], model="google/gemini-2.0-flash-001")

        self.assertEqual(resp.provider, "gemini")
        self.assertEqual(resp.text, "from gemini")
        self.assertTrue(resp.fallback_used)
        self.assertEqual(len(calls), 2)

    def test_both_providers_fail_raises_unavailable(self) -> None:
        client = LLMClient(openrouter_key="sk-or-a", gemini_key="gem-b")

        def fake_open(req, timeout=0):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            if "openrouter.ai" in url:
                raise urllib.error.HTTPError(url, 503, "down", hdrs=None, fp=io.BytesIO(b"{}"))
            raise urllib.error.HTTPError(url, 500, "down", hdrs=None, fp=io.BytesIO(b"{}"))

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(LLMUnavailableError) as ctx:
                client.complete([{"role": "user", "content": "Hi"}])

        msg = str(ctx.exception)
        self.assertNotIn("sk-or-a", msg)
        self.assertNotIn("gem-b", msg)
        self.assertIn("openrouter", msg.lower())

    def test_no_keys_raises_unavailable(self) -> None:
        client = LLMClient(openrouter_key="", gemini_key="")
        with self.assertRaises(LLMUnavailableError) as ctx:
            client.complete([{"role": "user", "content": "Hi"}])
        self.assertIn("no llm provider", str(ctx.exception).lower())

    def test_errors_never_contain_api_key(self) -> None:
        secret = "sk-or-supersecret-98765"
        client = LLMClient(openrouter_key=secret, gemini_key="")

        def fake_open(req, timeout=0):
            url = req.full_url if hasattr(req, "full_url") else req.get_full_url()
            raise TimeoutError("timed out")

        with patch("urllib.request.urlopen", side_effect=fake_open):
            with self.assertRaises(LLMUnavailableError) as ctx:
                client.complete([{"role": "user", "content": "Hi"}])
        self.assertNotIn(secret, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()