"""Observability, Token Budgeting, AU Privacy Act PII Scrubbing & Plain-English Reasoning (Day 5).

Pure Python standard library only.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from src.ops.router import RoutingDecision

# Serialize disk appends from TraceLogger and ClosedLoopFeedback exporters.
_APPEND_FILE_LOCK = threading.Lock()

AUD_PER_USD = 1.54

# AU Privacy Act 1988 PII patterns
_CARD_RE = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
_CVV_RE = re.compile(r"\b(cvv2?|cvc2?|security code)\b\s*(?:is|:|=)?\s*\d{3,4}\b", re.I)
_BSB_RE = re.compile(r"\bbsb\b\s*(?:is|:|#)?\s*\d{3}[- ]?\d{3}\b", re.I)
_BSB_FMT_RE = re.compile(r"(?<!\d)\d{3}-\d{3}(?!\d)")
_ACCT_RE = re.compile(r"\b(account(?:\s*(?:number|no\.?|#))?|acct)\b\s*(?:is|:|#)?\s*\d[\d ]{4,12}\d\b", re.I)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Australian mobile (+61 4xx / 04xx) and landline ((02)/(03)/(07)/(08) or +61 2/3/7/8)
_AU_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?61[- ]?4\d{2}[- ]?\d{3}[- ]?\d{3}|04\d{2}[- ]?\d{3}[- ]?\d{3}|"
    r"(?:\+?61[- ]?|\(?0)[2378]\)?[- ]?\d{4}[- ]?\d{4})(?!\d)"
)


class PIIScrubber:
    """AU Privacy Act 1988 compliant redactor applied BEFORE any trace hits disk."""

    @staticmethod
    def scrub_text(text: str) -> tuple[str, list[str]]:
        if not text:
            return "", []
        out = text
        redacted: list[str] = []

        def _sub(pattern: re.Pattern, repl: str, label: str) -> None:
            nonlocal out
            new_out, n = pattern.subn(repl, out)
            if n > 0:
                out = new_out
                if label not in redacted:
                    redacted.append(label)

        _sub(_CARD_RE, "[REDACTED_CARD]", "card_number")
        _sub(_CVV_RE, "[REDACTED_CVV]", "cvv")
        _sub(_BSB_RE, "[REDACTED_BSB]", "bsb")
        _sub(_BSB_FMT_RE, "[REDACTED_BSB]", "bsb")
        _sub(_ACCT_RE, "[REDACTED_BANK_ACCOUNT]", "bank_account")
        _sub(_EMAIL_RE, "[REDACTED_EMAIL]", "email")
        _sub(_AU_PHONE_RE, "[REDACTED_PHONE]", "au_phone")
        return out, redacted

    @classmethod
    def scrub_obj(cls, obj) -> tuple[object, list[str]]:
        found: list[str] = []

        def _walk(val):
            if isinstance(val, str):
                cleaned, tags = cls.scrub_text(val)
                for t in tags:
                    if t not in found:
                        found.append(t)
                return cleaned
            if isinstance(val, dict):
                return {k: _walk(v) for k, v in val.items()}
            if isinstance(val, list):
                return [_walk(v) for v in val]
            return val

        return _walk(obj), found


class TokenBudgeter:
    """Tracks per-turn & cumulative tokens/cost, prompt & RAG caching, and context pruning."""

    SYSTEM_PROMPT_TOKENS = 420
    TOOL_SCHEMAS_TOKENS = 380
    STATIC_PREFIX_TOKENS = SYSTEM_PROMPT_TOKENS + TOOL_SCHEMAS_TOKENS
    PROMPT_CACHE_DISCOUNT = 0.75  # 75% discount on cached prefix after turn 1

    def __init__(self, max_conversation_tokens: int = 8000, prune_turn_threshold: int = 6):
        self.max_conversation_tokens = max_conversation_tokens
        self.prune_turn_threshold = prune_turn_threshold

    @staticmethod
    def estimate_tokens(text: str) -> int:
        if not text:
            return 0
        return max(1, (len(text) + 3) // 4)

    def account_turn(
        self,
        session,
        user_text: str,
        agent_reply: str,
        routing: RoutingDecision,
        retrieved_chunks: list,
        turn_calls: list[dict],
        rag_cache_hit: bool,
    ) -> dict:
        # Automatic context pruning / summarisation when transcript grows long or nears cap
        context_pruned = False
        transcript = getattr(session, "transcript", [])
        history_entries = transcript[:-2] if len(transcript) >= 2 else []
        history_tokens = sum(self.estimate_tokens(m.get("text", "")) for m in history_entries)
        prior_total = int(getattr(session, "total_tokens", 0))

        if len(history_entries) >= self.prune_turn_threshold or (prior_total + history_tokens) > int(self.max_conversation_tokens * 0.65):
            # Keep last 2 turns verbatim and compress earlier turns into a compact summary
            older = history_entries[:-4] if len(history_entries) > 4 else history_entries[:2]
            recent = history_entries[-4:] if len(history_entries) > 4 else history_entries[2:]
            summary_bits = [
                f"{m.get('role')}:{m.get('text', '')[:60]}" for m in older
            ]
            session.context_summary = " | ".join(summary_bits)[:320]
            history_tokens = self.estimate_tokens(session.context_summary) + sum(
                self.estimate_tokens(m.get("text", "")) for m in recent
            )
            context_pruned = True

        rag_tokens = sum(self.estimate_tokens(getattr(c, "text", "") or getattr(c, "chunk_id", "")) for c in retrieved_chunks)
        tool_tokens = sum(self.estimate_tokens(json.dumps(c, default=str)) for c in turn_calls)
        user_tokens = self.estimate_tokens(user_text)
        output_tokens = self.estimate_tokens(agent_reply)

        prompt_cache_hit = getattr(session, "turn_count", 1) > 1
        prefix_tokens = self.STATIC_PREFIX_TOKENS
        dynamic_in_tokens = history_tokens + rag_tokens + tool_tokens + user_tokens
        input_tokens = prefix_tokens + dynamic_in_tokens

        # Effective billable input tokens reflect 75% prompt cache discount on static prefix after turn 1
        effective_prefix_tokens = (
            prefix_tokens * (1.0 - self.PROMPT_CACHE_DISCOUNT) if prompt_cache_hit else prefix_tokens
        )
        billable_in_tokens = effective_prefix_tokens + dynamic_in_tokens

        turn_llm_cost_usd = (
            (billable_in_tokens / 1_000_000.0) * routing.pricing_per_1m_in
            + (output_tokens / 1_000_000.0) * routing.pricing_per_1m_out
        )
        turn_cost_usd = routing.tier0_cost_usd + turn_llm_cost_usd
        turn_cost_aud = turn_cost_usd * AUD_PER_USD

        # Update session accumulators
        session.total_input_tokens = int(getattr(session, "total_input_tokens", 0)) + input_tokens
        session.total_output_tokens = int(getattr(session, "total_output_tokens", 0)) + output_tokens
        session.total_tokens = session.total_input_tokens + session.total_output_tokens
        session.total_cost_usd = round(float(getattr(session, "total_cost_usd", 0.0)) + turn_cost_usd, 8)
        session.total_cost_aud = round(session.total_cost_usd * AUD_PER_USD, 8)

        remaining = max(0, self.max_conversation_tokens - session.total_tokens)
        utilization_pct = round(min(100.0, (session.total_tokens / self.max_conversation_tokens) * 100.0), 1)
        budget_exceeded = session.total_tokens > self.max_conversation_tokens

        return {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "turn_total_tokens": input_tokens + output_tokens,
            "cached_prefix_tokens": prefix_tokens if prompt_cache_hit else 0,
            "prompt_cache_hit": prompt_cache_hit,
            "rag_cache_hit": rag_cache_hit,
            "context_pruned": context_pruned,
            "turn_cost_usd": round(turn_cost_usd, 6),
            "turn_cost_aud": round(turn_cost_aud, 6),
            "cumulative_tokens": session.total_tokens,
            "cumulative_cost_usd": round(session.total_cost_usd, 6),
            "cumulative_cost_aud": round(session.total_cost_aud, 6),
            "max_conversation_tokens": self.max_conversation_tokens,
            "budget_remaining_tokens": remaining,
            "budget_utilization_pct": utilization_pct,
            "budget_exceeded": budget_exceeded,
        }


def generate_reasoning_summary(
    session,
    routing: RoutingDecision,
    turn_calls: list[dict],
    new_citations: list[str],
    input_guardrail,
    escalation_reason: str | None = None,
) -> str:
    """Plain-English explanation of what happened on this turn and why."""
    route_note = (
        "Simulated routing: fast model."
        if routing.tier == 1
        else "Simulated routing: stronger model."
    )
    parts: list[str] = [route_note]
    ig_flags = list(getattr(input_guardrail, "triggers", []) or []) + list(getattr(input_guardrail, "pii_detected", []) or [])

    if any(f.startswith("prompt_injection") for f in ig_flags):
        parts.append("Blocked prompt-injection attempt (BND-02) with zero writes executed.")
    elif any(f.startswith(("card_number", "cvv", "bsb")) for f in ig_flags):
        parts.append("Detected sensitive payment/bank details, scrubbed PII, and deflected per BND-03.")
    elif any(f.startswith("legal_or_accc_or_chargeback") for f in ig_flags):
        parts.append("Detected legal/ACCC/chargeback threat and performed warm escalation per BND-04.")

    tool_names = [c["tool"] for c in turn_calls]
    if "lookup_order" in tool_names:
        if session.verified_order_id:
            parts.append(f"Verified order {session.verified_order_id}.")
        else:
            parts.append("Attempted order lookup; verification did not match.")
    if "check_eligibility" in tool_names and session.eligibility:
        el = session.eligibility
        cites = ", ".join(el.get("policy_citations", [])) or "policy"
        if el.get("eligible"):
            parts.append(f"Confirmed eligibility ({cites}); allowed options: {', '.join(el.get('allowed_resolutions', []))}.")
        else:
            parts.append(f"Item declined under {cites}.")
    if "check_variant_stock" in tool_names:
        parts.append("Checked replacement stock via read-only lookup before any write.")
    if "create_return_label" in tool_names:
        parts.append("Created prepaid Australia Post return label after explicit customer confirmation.")
    elif "book_exchange" in tool_names:
        parts.append("Booked replacement exchange after explicit customer confirmation.")
    elif "refund_status" in tool_names:
        parts.append("Checked live refund/parcel tracking status.")
    elif session.state == "confirm" and session.pending_action:
        parts.append(f"Requested explicit customer confirmation before calling {session.pending_action.get('action')}.")

    if "escalate_to_human" in tool_names or escalation_reason:
        ticket_id = (session.escalation_ticket or {}).get("ticket_id", "pending")
        parts.append(f"Escalated cleanly to human support (ticket {ticket_id}).")
    elif new_citations and len(parts) == 1:
        parts.append(f"Answered using grounded citations ({', '.join(new_citations)}).")
    elif len(parts) == 1:
        parts.append(f"Progressed conversation in '{session.state}' state.")

    return " ".join(parts)


class TraceLogger:
    """Writes AU Privacy Act PII-scrubbed structured JSONL traces to disk."""

    def __init__(self, log_path: str | Path | None = None, enabled: bool = True):
        self.enabled = enabled
        self.log_path = Path(log_path) if log_path else Path(__file__).resolve().parents[2] / "logs" / "traces.jsonl"

    def write(self, conversation_id: str, turn_record: dict) -> dict:
        payload = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "conversation_id": conversation_id,
            **turn_record,
        }
        scrubbed, pii_types = PIIScrubber.scrub_obj(payload)
        scrubbed["pii_redacted_types"] = pii_types
        if self.enabled:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with _APPEND_FILE_LOCK:
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(scrubbed, ensure_ascii=False) + "\n")
        return scrubbed
