"""Render Cron Job entrypoint — purge all demo sessions / mock mutations daily."""
from __future__ import annotations

import os
import sys
import urllib.error
import urllib.request


def main() -> int:
    base = os.environ.get("RESET_BASE_URL", "").rstrip("/")
    secret = os.environ.get("CRON_SECRET", "")
    if not base or not secret:
        print("RESET_BASE_URL and CRON_SECRET are required", file=sys.stderr)
        return 1
    if not base.startswith("http"):
        base = f"https://{base}"
    url = f"{base}/api/cron/reset-demo"
    req = urllib.request.Request(url, method="POST", headers={"X-Cron-Secret": secret})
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