"""OpenRouter and Gemini chat-completions client (stdlib only)."""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from src.guardrails.filters import (
    ACCOUNT_RE,
    BSB_FORMAT_RE,
    BSB_RE,
    CARD_CANDIDATE_RE,
    CVV_RE,
    CVV_REVERSED_RE,
    luhn_valid,
)

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"

_PROVIDER_ORDER = ("openrouter", "gemini")
_COOLDOWN_S = 60.0
_MAX_CALL_TIMEOUT_S = 15.0

_fail_lock = threading.Lock()
_fail_times: dict[str, float] = {}


class LLMUnavailableError(Exception):
    """No provider is ready or all are in cooldown."""


class ProviderError(Exception):
    """A single provider call failed in a classified way."""

    def __init__(self, provider: str, category: str, status: int | None = None) -> None:
        self.provider = provider
        self.category = category
        self.status = status
        msg = f"{provider}:{category}"
        if status is not None:
            msg = f"{msg}:{status}"
        super().__init__(msg)


@dataclass
class ChatCompletionResult:
    text: str | None
    tool_calls: list[dict[str, Any]]
    assistant_message: dict[str, Any]
    provider: str
    model: str
    usage: dict[str, int]
    cost_usd: float | None
    latency_ms: float


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def _openrouter_config() -> tuple[str, str, str] | None:
    key = _env("OPENROUTER_API_KEY")
    fast = _env("RETURNS_DESK_FAST_MODEL")
    heavy = _env("RETURNS_DESK_HEAVY_MODEL")
    if key and fast and heavy:
        return key, fast, heavy
    return None


def _gemini_config() -> tuple[str, str, str] | None:
    key = _env("GEMINI_API_KEY")
    fast = _env("GEMINI_FAST_MODEL")
    heavy = _env("GEMINI_HEAVY_MODEL")
    if key and fast and heavy:
        return key, fast, heavy
    return None


def _provider_ready(name: str) -> bool:
    if name == "openrouter":
        return _openrouter_config() is not None
    if name == "gemini":
        return _gemini_config() is not None
    return False


def llm_ready() -> bool:
    return any(_provider_ready(p) for p in _PROVIDER_ORDER)


def _record_provider_failure(provider: str) -> None:
    with _fail_lock:
        _fail_times[provider] = time.monotonic()


def _provider_in_cooldown(provider: str) -> bool:
    with _fail_lock:
        ts = _fail_times.get(provider)
    if ts is None:
        return False
    return (time.monotonic() - ts) < _COOLDOWN_S


def clear_provider_failures_for_tests() -> None:
    """Reset cooldown state (tests only)."""
    with _fail_lock:
        _fail_times.clear()


def available_providers() -> list[str]:
    ready = [p for p in _PROVIDER_ORDER if _provider_ready(p) and not _provider_in_cooldown(p)]
    if not ready:
        raise LLMUnavailableError("no LLM providers available")
    return ready


def mask_payment_data(text: str) -> str:
    """Mask cards, CVV, BSB and account numbers; keep emails and postcodes."""
    if not text:
        return text

    def _card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            return "[CARD_REDACTED]"
        return m.group()

    text = CARD_CANDIDATE_RE.sub(_card, text)

    def _cvv(m: re.Match[str]) -> str:
        return f"{m.group(1)} [CVV_REDACTED]"

    text = CVV_RE.sub(_cvv, text)

    def _cvv_rev(m: re.Match[str]) -> str:
        return f"[CVV_REDACTED] {m.group(2)}"

    text = CVV_REVERSED_RE.sub(_cvv_rev, text)

    def _bsb(m: re.Match[str]) -> str:
        return m.group().replace(m.group(1), "[BSB_REDACTED]")

    text = BSB_RE.sub(_bsb, text)
    text = BSB_FORMAT_RE.sub("[BSB_REDACTED]", text)

    def _acct(m: re.Match[str]) -> str:
        return m.group().replace(m.group(2), "[ACCOUNT_REDACTED]")

    return ACCOUNT_RE.sub(_acct, text)


def _model_for_provider(provider: str, tier: int) -> str:
    if provider == "openrouter":
        cfg = _openrouter_config()
        assert cfg is not None
        return cfg[2] if tier == 2 else cfg[1]
    cfg = _gemini_config()
    assert cfg is not None
    return cfg[2] if tier == 2 else cfg[1]


def _http_category(status: int) -> str:
    if status == 400:
        return "bad_request"
    if status == 401:
        return "unauthorized"
    if status == 402:
        return "payment_required"
    if status == 403:
        return "forbidden"
    if status == 404:
        return "not_found"
    if status == 408:
        return "timeout"
    if status == 413:
        return "payload_too_large"
    if status == 429:
        return "rate_limited"
    if 500 <= status <= 599:
        return "server_error"
    return "http_error"


def _raise_provider_http(provider: str, exc: urllib.error.HTTPError) -> None:
    status = getattr(exc, "code", None)
    if status is None:
        status = getattr(exc, "status", None)
    category = _http_category(int(status)) if status is not None else "http_error"
    raise ProviderError(provider, category, int(status) if status is not None else None) from exc


def _parse_tool_calls(
    provider: str,
    raw_message: dict[str, Any],
) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Return text, normalized tool_calls, assistant_message copy."""
    message = dict(raw_message)
    text = message.get("content")
    if text is not None and not isinstance(text, str):
        text = str(text)
    if text == "":
        text = None

    normalized: list[dict[str, Any]] = []
    raw_tc = message.get("tool_calls") or []
    out_tc: list[dict[str, Any]] = []
    for call in raw_tc:
        c = dict(call)
        fn = dict(c.get("function") or {})
        arg_str = fn.get("arguments")
        if arg_str is None:
            arg_str = "{}"
        if isinstance(arg_str, dict):
            args_obj = arg_str
            fn["arguments"] = json.dumps(args_obj)
        else:
            try:
                parsed = json.loads(arg_str)
            except json.JSONDecodeError as exc:
                raise ProviderError(provider, "invalid_tool_arguments", None) from exc
            if not isinstance(parsed, dict):
                raise ProviderError(provider, "invalid_tool_arguments", None)
            args_obj = parsed
            fn["arguments"] = arg_str
        c["function"] = fn
        out_tc.append(c)
        normalized.append({
            "id": c.get("id", ""),
            "name": fn.get("name", ""),
            "arguments": args_obj,
        })

    message["tool_calls"] = out_tc
    has_text = bool(text and str(text).strip())
    has_tools = bool(normalized)
    if not has_text and not has_tools:
        raise ProviderError(provider, "empty_completion", None)

    return text, normalized, message


def _usage_dict(raw: dict[str, Any] | None) -> dict[str, int]:
    u = raw or {}
    return {
        "prompt_tokens": int(u.get("prompt_tokens", 0) or 0),
        "completion_tokens": int(u.get("completion_tokens", 0) or 0),
        "total_tokens": int(u.get("total_tokens", 0) or 0),
    }


def _cost_usd_from_usage(raw: dict[str, Any] | None) -> float | None:
    if not raw:
        return None
    for key in ("total_cost", "cost"):
        if key in raw and raw[key] is not None:
            try:
                return float(raw[key])
            except (TypeError, ValueError):
                return None
    return None


def _normalize_response(provider: str, model: str, body: dict[str, Any], latency_ms: float) -> ChatCompletionResult:
    if body.get("error"):
        err = body["error"]
        code = err.get("code") if isinstance(err, dict) else None
        status = int(code) if isinstance(code, int) else 200
        cat = _http_category(status) if isinstance(code, int) and code >= 400 else "api_error"
        raise ProviderError(provider, cat, status if isinstance(code, int) else None)

    choices = body.get("choices")
    if not choices:
        raise ProviderError(provider, "no_choices", None)

    choice = choices[0]
    if choice.get("error"):
        raise ProviderError(provider, "choice_error", None)
    if choice.get("finish_reason") == "error":
        raise ProviderError(provider, "finish_error", None)

    message = choice.get("message") or {}
    text, tool_calls, assistant_message = _parse_tool_calls(provider, message)

    return ChatCompletionResult(
        text=text,
        tool_calls=tool_calls,
        assistant_message=assistant_message,
        provider=provider,
        model=model,
        usage=_usage_dict(body.get("usage")),
        cost_usd=_cost_usd_from_usage(body.get("usage")),
        latency_ms=latency_ms,
    )


def _call_timeout(provider: str, deadline: float | None) -> float:
    if deadline is None:
        return _MAX_CALL_TIMEOUT_S
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProviderError(provider, "deadline_exceeded", None)
    return min(_MAX_CALL_TIMEOUT_S, remaining)


def _post_json(
    provider: str,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_s: float,
) -> tuple[dict[str, Any], float]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        exc.read()
        if exc.code in (400, 401, 402, 403, 404, 408, 413, 429) or 500 <= exc.code <= 599:
            _raise_provider_http(provider, exc)
        raise ProviderError(provider, "http_error", exc.code) from exc
    except TimeoutError as exc:
        raise ProviderError(provider, "timeout", 408) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ProviderError(provider, "timeout", 408) from exc
        raise ProviderError(provider, "network_error", None) from exc

    latency_ms = (time.perf_counter() - t0) * 1000.0
    try:
        return json.loads(raw), latency_ms
    except json.JSONDecodeError as exc:
        raise ProviderError(provider, "invalid_json", None) from exc


def _invoke_provider(
    provider: str,
    messages: list[dict[str, Any]],
    *,
    tier: int,
    tools: list[dict[str, Any]] | None,
    deadline: float | None,
) -> ChatCompletionResult:
    if not _provider_ready(provider):
        raise ProviderError(provider, "not_configured", None)
    if _provider_in_cooldown(provider):
        raise ProviderError(provider, "cooldown", None)

    model = _model_for_provider(provider, tier)
    payload: dict[str, Any] = {"model": model, "messages": messages}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    timeout_s = _call_timeout(provider, deadline)

    try:
        if provider == "openrouter":
            key = _openrouter_config()[0]
            headers = {
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            }
            body, latency_ms = _post_json(provider, OPENROUTER_URL, payload, headers, timeout_s)
            return _normalize_response(provider, model, body, latency_ms)

        key = _gemini_config()[0]
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        body, latency_ms = _post_json(provider, GEMINI_OPENAI_URL, payload, headers, timeout_s)
        return _normalize_response(provider, model, body, latency_ms)
    except ProviderError as exc:
        if exc.category not in ("cooldown", "not_configured"):
            _record_provider_failure(provider)
        raise


def chat_completion(
    messages: list[dict[str, Any]],
    *,
    tier: int = 1,
    tools: list[dict[str, Any]] | None = None,
    provider: str | None = None,
    deadline: float | None = None,
) -> ChatCompletionResult:
    """Call OpenRouter, then Gemini, unless ``provider`` pins a single backend."""
    if provider is not None:
        if provider not in _PROVIDER_ORDER:
            raise ProviderError(provider, "unknown_provider", None)
        return _invoke_provider(provider, messages, tier=tier, tools=tools, deadline=deadline)

    last_err: ProviderError | None = None
    try:
        names = available_providers()
    except LLMUnavailableError:
        raise

    for name in names:
        try:
            return _invoke_provider(name, messages, tier=tier, tools=tools, deadline=deadline)
        except ProviderError as exc:
            last_err = exc
            continue

    if last_err is not None:
        raise last_err
    raise LLMUnavailableError("no LLM providers available")