"""Render Cron Job entrypoint — purge all demo sessions / mock mutations daily."""
from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request


def _request_base_url(raw: str) -> str:
    """Build a URL prefix for the web service (Render private hostport or public host)."""
    base = raw.strip().rstrip("/")
    if base.startswith("http://") or base.startswith("https://"):
        return base
    # hostport from Render blueprint (internal private network), e.g. returnsdesk:10000
    if ":" in base:
        return f"http://{base}"
    # Public hostname only, e.g. returnsdesk.onrender.com
    return f"https://{base}"


def main() -> int:
    base = _request_base_url(os.environ.get("RESET_BASE_URL", ""))
    secret = os.environ.get("CRON_SECRET", "")
    if not base or not secret:
        print("RESET_BASE_URL and CRON_SECRET are required", file=sys.stderr)
        return 1
    url = f"{base}/api/cron/reset-demo"
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "X-Cron-Secret": secret,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode("utf-8")
            print(body)
            return 0 if 200 <= resp.status < 300 else 1
    except urllib.error.HTTPError as e:
        print(e.read().decode("utf-8", errors="replace"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())