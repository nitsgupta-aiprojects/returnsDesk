"""Probe Gemini / OpenRouter model slugs (loads .env; no stdout secrets)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.load_env import load_dotenv  # noqa: E402

load_dotenv(ROOT)

from src.llm.client import (  # noqa: E402
    ProviderError,
    clear_provider_failures_for_tests,
    chat_completion,
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "ping",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

MSG = [
    {"role": "system", "content": "Reply with exactly: LLM_OK"},
    {"role": "user", "content": "Go."},
]


def try_model(provider: str, model: str, *, tools: bool = False) -> str:
    env_backup: dict[str, str | None] = {}
    if provider == "openrouter":
        for key in ("RETURNS_DESK_FAST_MODEL", "RETURNS_DESK_HEAVY_MODEL"):
            env_backup[key] = os.environ.get(key)
        os.environ["RETURNS_DESK_FAST_MODEL"] = model
        os.environ["RETURNS_DESK_HEAVY_MODEL"] = model
    elif provider == "gemini":
        for key in ("GEMINI_FAST_MODEL", "GEMINI_HEAVY_MODEL"):
            env_backup[key] = os.environ.get(key)
        os.environ["GEMINI_FAST_MODEL"] = model
        os.environ["GEMINI_HEAVY_MODEL"] = model
    clear_provider_failures_for_tests()
    try:
        r = chat_completion(
            MSG,
            tier=1,
            tools=TOOLS if tools else None,
            provider=provider,
            deadline=None,
        )
        text = (r.text or "").strip().replace("\n", " ")[:60]
        return f"OK latency={r.latency_ms:.0f}ms text={text!r}"
    except ProviderError as exc:
        return f"FAIL {exc}"
    finally:
        for key, val in env_backup.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val


def main() -> None:
    gemini_candidates = [
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
        "gemini-2.0-flash-001",
        "gemini-2.0-flash",
    ]
    or_candidates = [
        "google/gemini-2.5-flash-lite",
        "google/gemini-2.5-flash-preview-05-20",
        "google/gemini-2.5-flash-preview-09-2025",
        "google/gemini-2.5-flash",
        "google/gemini-2.0-flash-001",
        "meta-llama/llama-3.3-70b-instruct",
        "meta-llama/llama-3.1-8b-instruct",
        "qwen/qwen-2.5-72b-instruct",
    ]
    print("=== Gemini (direct API) text ===")
    for m in gemini_candidates:
        print(m, try_model("gemini", m, tools=False))
    print("=== Gemini tools ===")
    for m in ["gemini-2.5-flash-lite", "gemini-2.5-flash"]:
        print(m, try_model("gemini", m, tools=True))
    print("=== OpenRouter text ===")
    for m in or_candidates:
        print(m, try_model("openrouter", m, tools=False))
    print("=== OpenRouter tools ===")
    for m in [
        "google/gemini-2.5-flash-lite",
        "google/gemini-2.5-flash-preview-05-20",
        "meta-llama/llama-3.3-70b-instruct",
    ]:
        print(m, try_model("openrouter", m, tools=True))


if __name__ == "__main__":
    main()