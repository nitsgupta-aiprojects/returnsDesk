"""Cron reset URL construction (Render private hostport vs public hostname)."""
from __future__ import annotations

import unittest

from scripts.cron_reset_demo import _request_base_url


class TestCronResetBaseUrl(unittest.TestCase):
    def test_hostport_uses_http(self) -> None:
        self.assertEqual(
            _request_base_url("returnsdesk:10000"),
            "http://returnsdesk:10000",
        )

    def test_public_host_uses_https(self) -> None:
        self.assertEqual(
            _request_base_url("returnsdesk.onrender.com"),
            "https://returnsdesk.onrender.com",
        )

    def test_explicit_scheme_preserved(self) -> None:
        self.assertEqual(
            _request_base_url("http://127.0.0.1:8765"),
            "http://127.0.0.1:8765",
        )


if __name__ == "__main__":
    unittest.main()