"""OpenRouter-first LLM client with Gemini fallback (stdlib only)."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from src.guardrails.filters import mask_pii


class LLMUnavailableError(Exception):
    """Raised when no provider can complete the request."""


@dataclass
class LLMResponse:
    text: str | None
    tool_calls: list[dict]
    provider: str
    model: str
    fallback_used: bool
    usage: dict[str, int]
    latency_ms: float

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "tool_calls": list(self.tool_calls),
            "provider": self.provider,
            "model": self.model,
            "fallback_used": self.fallback_used,
            "usage": dict(self.usage),
            "latency_ms": round(self.latency_ms, 3),
        }


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _sanitize_text(text: str) -> str:
    masked, _ = mask_pii(text or "")
    return masked


def _sanitize_messages(messages: list[dict]) -> list[dict]:
    """Mask PII in outbound chat payloads before any provider call."""
    out: list[dict] = []
    for msg in messages:
        m = dict(msg)
        if isinstance(m.get("content"), str):
            m["content"] = _sanitize_text(m["content"])
        elif isinstance(m.get("content"), list):
            parts = []
            for part in m["content"]:
                if isinstance(part, dict) and part.get("type") == "text":
                    p = dict(part)
                    p["text"] = _sanitize_text(str(p.get("text", "")))
                    parts.append(p)
                else:
                    parts.append(part)
            m["content"] = parts
        if m.get("tool_calls"):
            tc = []
            for call in m["tool_calls"]:
                c = dict(call)
                if "function" in c and isinstance(c["function"], dict):
                    fn = dict(c["function"])
                    if isinstance(fn.get("arguments"), str):
                        fn["arguments"] = _sanitize_text(fn["arguments"])
                    c["function"] = fn
                tc.append(c)
            m["tool_calls"] = tc
        out.append(m)
    return out


def _sanitize_tools(tools: list[dict] | None) -> list[dict] | None:
    if not tools:
        return tools
    return json.loads(_sanitize_text(json.dumps(tools)))


def _failover_status(exc: BaseException, http_status: int | None = None) -> bool:
    if http_status in (401, 403, 429, 500, 502, 503, 504):
        return True
    if isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403, 429, 500, 502, 503, 504):
        return True
    if isinstance(exc, (TimeoutError, urllib.error.URLError)):
        return True
    return False


def _safe_error_message(provider: str, exc: BaseException) -> str:
    return f"{provider} request failed: {exc.__class__.__name__}"


class LLMClient:
    """Chat completions with optional tools; OpenRouter then Gemini."""

    OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
    GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(
        self,
        *,
        openrouter_key: str | None = None,
        gemini_key: str | None = None,
        fast_model: str | None = None,
        heavy_model: str | None = None,
        timeout_s: float = 60.0,
    ):
        self.openrouter_key = openrouter_key if openrouter_key is not None else _env("OPENROUTER_API_KEY")
        self.gemini_key = gemini_key if gemini_key is not None else _env("GEMINI_API_KEY")
        self.fast_model = fast_model or _env("RETURNS_DESK_FAST_MODEL", "google/gemini-2.0-flash-001")
        self.heavy_model = heavy_model or _env("RETURNS_DESK_HEAVY_MODEL", "google/gemini-2.0-flash-001")
        self.timeout_s = timeout_s

    def resolve_model(self, tier: int) -> str:
        return self.heavy_model if tier == 2 else self.fast_model

    def gemini_model_id(self, openrouter_style: str) -> str:
        if openrouter_style.startswith("google/"):
            return openrouter_style.split("/", 1)[1]
        return openrouter_style

    def complete(
        self,
        messages: list[dict],
        *,
        model: str | None = None,
        tools: list[dict] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        tier: int = 1,
    ) -> LLMResponse:
        model = model or self.resolve_model(tier)
        clean_messages = _sanitize_messages(messages)
        clean_tools = _sanitize_tools(tools)
        errors: list[str] = []

        if self.openrouter_key:
            try:
                return self._complete_openrouter(
                    clean_messages, model=model, tools=clean_tools,
                    temperature=temperature, max_tokens=max_tokens, fallback_used=False,
                )
            except Exception as exc:
                status = exc.code if isinstance(exc, urllib.error.HTTPError) else None
                errors.append(_safe_error_message("openrouter", exc))
                if not (self.gemini_key and _failover_status(exc, status)):
                    raise LLMUnavailableError("; ".join(errors)) from exc

        if self.gemini_key:
            try:
                return self._complete_gemini(
                    clean_messages, model=self.gemini_model_id(model), tools=clean_tools,
                    temperature=temperature, max_tokens=max_tokens,
                    fallback_used=bool(self.openrouter_key),
                )
            except Exception as exc:
                errors.append(_safe_error_message("gemini", exc))
                raise LLMUnavailableError("; ".join(errors)) from exc

        raise LLMUnavailableError("no LLM provider API key configured")

    def _http_json(
        self,
        url: str,
        payload: dict,
        headers: dict[str, str],
    ) -> tuple[dict, float]:
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            exc.read()
            raise
        latency_ms = (time.perf_counter() - t0) * 1000.0
        return data, latency_ms

    def _complete_openrouter(
        self,
        messages: list[dict],
        *,
        model: str,
        tools: list[dict] | None,
        temperature: float,
        max_tokens: int | None,
        fallback_used: bool,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        headers = {
            "Authorization": f"Bearer {self.openrouter_key}",
            "Content-Type": "application/json",
        }
        data, latency_ms = self._http_json(self.OPENROUTER_URL, payload, headers)
        choice = data["choices"][0]["message"]
        usage = data.get("usage") or {}
        tool_calls = choice.get("tool_calls") or []
        return LLMResponse(
            text=choice.get("content"),
            tool_calls=list(tool_calls),
            provider="openrouter",
            model=model,
            fallback_used=fallback_used,
            usage={
                "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
                "total_tokens": int(usage.get("total_tokens", 0) or 0),
            },
            latency_ms=latency_ms,
        )

    def _openai_messages_to_gemini(self, messages: list[dict]) -> tuple[list[dict], str | None]:
        contents: list[dict] = []
        system_instruction: str | None = None
        for msg in messages:
            role = msg.get("role", "user")
            if role == "system":
                system_instruction = (system_instruction or "") + str(msg.get("content", "")) + "\n"
                continue
            gemini_role = "model" if role == "assistant" else "user"
            parts: list[dict] = []
            content = msg.get("content")
            if content:
                parts.append({"text": str(content)})
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                parts.append({
                    "functionCall": {
                        "name": fn.get("name"),
                        "args": json.loads(fn.get("arguments") or "{}"),
                    }
                })
            if msg.get("role") == "tool":
                parts = [{
                    "functionResponse": {
                        "name": msg.get("name", "tool"),
                        "response": {"output": str(content or "")},
                    }
                }]
                gemini_role = "user"
            if parts:
                contents.append({"role": gemini_role, "parts": parts})
        return contents, system_instruction.strip() if system_instruction else None

    def _openai_tools_to_gemini(self, tools: list[dict] | None) -> list[dict] | None:
        if not tools:
            return None
        decls = []
        for t in tools:
            fn = t.get("function") or t
            decls.append({
                "name": fn["name"],
                "description": fn.get("description", ""),
                "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
            })
        return [{"functionDeclarations": decls}]

    def _complete_gemini(
        self,
        messages: list[dict],
        *,
        model: str,
        tools: list[dict] | None,
        temperature: float,
        max_tokens: int | None,
        fallback_used: bool,
    ) -> LLMResponse:
        contents, system_instruction = self._openai_messages_to_gemini(messages)
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature},
        }
        if max_tokens is not None:
            payload["generationConfig"]["maxOutputTokens"] = max_tokens
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}
        gemini_tools = self._openai_tools_to_gemini(tools)
        if gemini_tools:
            payload["tools"] = gemini_tools

        url = f"{self.GEMINI_BASE}/{model}:generateContent?key={self.gemini_key}"
        headers = {"Content-Type": "application/json"}
        data, latency_ms = self._http_json(url, payload, headers)

        candidate = (data.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        for i, part in enumerate(parts):
            if "text" in part:
                text_parts.append(part["text"])
            if "functionCall" in part:
                fc = part["functionCall"]
                tool_calls.append({
                    "id": f"gemini_call_{i}",
                    "type": "function",
                    "function": {
                        "name": fc.get("name"),
                        "arguments": json.dumps(fc.get("args") or {}),
                    },
                })
        usage_meta = data.get("usageMetadata") or {}
        return LLMResponse(
            text="\n".join(text_parts) if text_parts else None,
            tool_calls=tool_calls,
            provider="gemini",
            model=model,
            fallback_used=fallback_used,
            usage={
                "prompt_tokens": int(usage_meta.get("promptTokenCount", 0) or 0),
                "completion_tokens": int(usage_meta.get("candidatesTokenCount", 0) or 0),
                "total_tokens": int(usage_meta.get("totalTokenCount", 0) or 0),
            },
            latency_ms=latency_ms,
        )