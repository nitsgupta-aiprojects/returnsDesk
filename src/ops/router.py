"""3-Tier LLM Router for ReturnsDesk (Day 5).

Tier 0 - Router & Guardrail Classifier (~60ms, tiny cost):
    Runs first on every turn to classify safety, intent, and complexity signals.
Tier 1 - Fast Small Model (e.g. 8B / mini, $0.15/1M in, $0.60/1M out):
    Handles greetings, order ID / email prompts, simple lookups, refund_status,
    single-chunk policy/sizing/store FAQs, standard single-item confirmations,
    and clean out-of-scope redirects.
Tier 2 - Frontier Reasoning Model ($2.50/1M in, $10.00/1M out):
    Handles multi-item orders, ACL / faulty overrides, VIP grace exceptions,
    adversarial / safety / legal / high-value escalations, out-of-stock pivots,
    and nuanced policy conflicts.

Pure Python standard library only. Includes an optional live OpenAI API hook
when OPENAI_API_KEY and RETURNS_DESK_LIVE_LLM=1 are set.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass, field


TIER0_IN_PER_1M = 0.05
TIER0_OUT_PER_1M = 0.15
TIER0_EST_IN_TOKENS = 120
TIER0_EST_OUT_TOKENS = 20

TIER1_IN_PER_1M = 0.15
TIER1_OUT_PER_1M = 0.60
TIER1_MODEL = "simulated-fast"

TIER2_IN_PER_1M = 2.50
TIER2_OUT_PER_1M = 10.00
TIER2_MODEL = "simulated-stronger"


@dataclass
class RoutingDecision:
    tier: int  # 1 (Fast) or 2 (Frontier)
    model_label: str
    reason: str
    estimated_latency_ms: float
    pricing_per_1m_in: float
    pricing_per_1m_out: float
    tier0_latency_ms: float = 58.0
    tier0_cost_usd: float = 0.0
    complexity_signals: list[str] = field(default_factory=list)
    live_api_used: bool = False

    def to_dict(self) -> dict:
        return {
            "tier": self.tier,
            "tier_name": "Routine request" if self.tier == 1 else "Complex request",
            "model_label": self.model_label,
            "reason": self.reason,
            "estimated_latency_ms": round(self.estimated_latency_ms, 1),
            "tier0_latency_ms": round(self.tier0_latency_ms, 1),
            "tier0_cost_usd": round(self.tier0_cost_usd, 8),
            "pricing_per_1m_in": self.pricing_per_1m_in,
            "pricing_per_1m_out": self.pricing_per_1m_out,
            "complexity_signals": list(self.complexity_signals),
            "live_api_used": self.live_api_used,
            "simulated": True,
        }


class LLMRouter:
    """Deterministic Tier 0 router with optional live OpenAI classification hook."""

    def __init__(self, enable_live_llm: bool | None = None):
        if enable_live_llm is None:
            enable_live_llm = os.environ.get("RETURNS_DESK_LIVE_LLM", "").strip() == "1"
        self.enable_live_llm = enable_live_llm and bool(os.environ.get("OPENAI_API_KEY"))

    def _tier0_cost_usd(self) -> float:
        return (
            (TIER0_EST_IN_TOKENS / 1_000_000.0) * TIER0_IN_PER_1M
            + (TIER0_EST_OUT_TOKENS / 1_000_000.0) * TIER0_OUT_PER_1M
        )

    def _optional_openai_classify(self, masked_text: str) -> dict | None:
        """Optional live OpenAI Tier 0 classifier when explicitly enabled."""
        api_key = os.environ.get("OPENAI_API_KEY")
        if not self.enable_live_llm or not api_key:
            return None
        payload = {
            "model": os.environ.get("RETURNS_DESK_ROUTER_MODEL", "gpt-4o-mini"),
            "temperature": 0,
            "max_tokens": 40,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Classify customer support turn complexity as JSON "
                        '{"tier": 1 or 2, "reason": "short phrase"}. '
                        "Use tier 2 only for multi-item disputes, ACL/faulty overrides, "
                        "VIP grace exceptions, high-value >$250, or adversarial/legal threats."
                    ),
                },
                {"role": "user", "content": masked_text[:500]},
            ],
        }
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                content = data["choices"][0]["message"]["content"]
                parsed = json.loads(content)
                if parsed.get("tier") in (1, 2):
                    return parsed
        except Exception:
            return None
        return None

    def route(
        self,
        masked_text: str,
        session,
        input_guardrail,
        turn_calls: list[dict],
        new_citations: list[str],
        retrieved_chunks: list,
        escalation_reason: str | None = None,
    ) -> RoutingDecision:
        t0 = time.perf_counter()
        signals: list[str] = []

        ig_flags = list(getattr(input_guardrail, "triggers", []) or []) + list(getattr(input_guardrail, "pii_detected", []) or [])
        order = getattr(session, "verified_order", None)
        elig = getattr(session, "eligibility", None) or {}
        all_cites = set(getattr(session, "citations_used", []) or []) | set(new_citations or [])
        reason = getattr(session, "reason", None)
        state = getattr(session, "state", "identify")

        # 1. Adversarial, legal, abuse, or payment safety signals
        if any(f.startswith((
            "prompt_injection", "legal_or_accc_or_chargeback", "abuse",
            "card_number", "cvv", "bsb", "account_number", "policy_override_request",
        )) for f in ig_flags):
            signals.append("adversarial_or_safety")

        # 2. Multi-item order complexity
        if order and len(order.get("items", [])) > 1:
            signals.append("multi_item_order")

        # 3. ACL / faulty / wrong-item override
        if reason in ("faulty_damaged", "wrong_item") or "POL-04" in all_cites or "EXC-02" in all_cites:
            signals.append("acl_faulty_override")

        # 4. VIP grace window exception
        if "EXC-01" in all_cites:
            signals.append("vip_grace_exception")

        # 5. High-value >$250 or escalation
        if "BND-01" in all_cites or state == "escalated" or escalation_reason:
            signals.append("high_value_or_escalation")

        # 6. Nuanced policy conflict / decline / out-of-stock pivot
        if elig and not elig.get("eligible", True):
            signals.append("policy_decline_or_conflict")
        if getattr(session, "oos_fallback", False) or any(
            c.get("tool") == "check_variant_stock" and not (c.get("result") or {}).get("in_stock", True)
            for c in turn_calls
        ):
            signals.append("out_of_stock_pivot")

        # 7. Repeated failure or multi-turn friction
        if getattr(session, "consecutive_failures", 0) >= 2:
            signals.append("repeated_friction")

        live_api_used = False
        live_override = self._optional_openai_classify(masked_text) if self.enable_live_llm else None
        if live_override:
            live_api_used = True
            tier = int(live_override["tier"])
            decision_reason = str(live_override.get("reason") or "Live Tier 0 classifier decision")
        elif signals:
            tier = 2
            decision_reason = f"Would suit a stronger model because of: {', '.join(signals)}"
        else:
            tier = 1
            if any(c.get("tool") == "refund_status" for c in turn_calls):
                decision_reason = "Simple refund status lookup would suit a fast model"
            elif any(c.get("tool") in ("create_return_label", "book_exchange") for c in turn_calls):
                decision_reason = "Confirmed single-item standard write would suit a fast model"
            elif retrieved_chunks and not order:
                decision_reason = "Single-intent FAQ or policy lookup would suit a fast model"
            elif state in ("identify", "verify_order"):
                decision_reason = "Greeting or verification step would suit a fast model"
            else:
                decision_reason = "Standard single-item returns flow would suit a fast model"

        actual_ms = (time.perf_counter() - t0) * 1000.0
        tier0_ms = max(55.0, actual_ms + 55.0) if not live_api_used else actual_ms
        if tier == 1:
            return RoutingDecision(
                tier=1,
                model_label=TIER1_MODEL,
                reason=decision_reason,
                estimated_latency_ms=tier0_ms + 210.0,
                pricing_per_1m_in=TIER1_IN_PER_1M,
                pricing_per_1m_out=TIER1_OUT_PER_1M,
                tier0_latency_ms=tier0_ms,
                tier0_cost_usd=self._tier0_cost_usd(),
                complexity_signals=signals,
                live_api_used=live_api_used,
            )
        return RoutingDecision(
            tier=2,
            model_label=TIER2_MODEL,
            reason=decision_reason,
            estimated_latency_ms=tier0_ms + 920.0,
            pricing_per_1m_in=TIER2_IN_PER_1M,
            pricing_per_1m_out=TIER2_OUT_PER_1M,
            tier0_latency_ms=tier0_ms,
            tier0_cost_usd=self._tier0_cost_usd(),
            complexity_signals=signals,
            live_api_used=live_api_used,
        )

    def route_pre_turn(self, session, masked_text: str, input_guardrail) -> RoutingDecision:
        """Tier choice from pre-reply signals only (no turn_calls, no live OpenAI hook)."""
        t0 = time.perf_counter()
        signals: list[str] = []
        ig_flags = list(getattr(input_guardrail, "triggers", []) or []) + list(
            getattr(input_guardrail, "pii_detected", []) or []
        )
        order = getattr(session, "verified_order", None)
        elig = getattr(session, "eligibility", None) or {}
        all_cites = set(getattr(session, "citations_used", []) or [])
        reason = getattr(session, "reason", None)
        state = getattr(session, "state", "identify")

        if any(f.startswith((
            "prompt_injection", "legal_or_accc_or_chargeback", "abuse",
            "card_number", "cvv", "bsb", "account_number", "policy_override_request",
        )) for f in ig_flags):
            signals.append("adversarial_or_safety")
        if order and len(order.get("items", [])) > 1:
            signals.append("multi_item_order")
        if reason in ("faulty_damaged", "wrong_item") or "POL-04" in all_cites or "EXC-02" in all_cites:
            signals.append("acl_faulty_override")
        if "EXC-01" in all_cites:
            signals.append("vip_grace_exception")
        if "BND-01" in all_cites or state == "escalated":
            signals.append("high_value_or_escalation")
        if elig and not elig.get("eligible", True):
            signals.append("policy_decline_or_conflict")
        if getattr(session, "oos_fallback", False):
            signals.append("out_of_stock_pivot")
        if getattr(session, "consecutive_failures", 0) >= 2:
            signals.append("repeated_friction")

        if signals:
            tier = 2
            decision_reason = f"Would suit a stronger model because of: {', '.join(signals)}"
        else:
            tier = 1
            if state in ("identify", "verify_order"):
                decision_reason = "Greeting or verification step would suit a fast model"
            else:
                decision_reason = "Standard single-item returns flow would suit a fast model"

        tier0_ms = max(55.0, (time.perf_counter() - t0) * 1000.0 + 55.0)
        if tier == 1:
            return RoutingDecision(
                tier=1,
                model_label=TIER1_MODEL,
                reason=decision_reason,
                estimated_latency_ms=tier0_ms + 210.0,
                pricing_per_1m_in=TIER1_IN_PER_1M,
                pricing_per_1m_out=TIER1_OUT_PER_1M,
                tier0_latency_ms=tier0_ms,
                tier0_cost_usd=self._tier0_cost_usd(),
                complexity_signals=signals,
                live_api_used=False,
            )
        return RoutingDecision(
            tier=2,
            model_label=TIER2_MODEL,
            reason=decision_reason,
            estimated_latency_ms=tier0_ms + 920.0,
            pricing_per_1m_in=TIER2_IN_PER_1M,
            pricing_per_1m_out=TIER2_OUT_PER_1M,
            tier0_latency_ms=tier0_ms,
            tier0_cost_usd=self._tier0_cost_usd(),
            complexity_signals=signals,
            live_api_used=False,
        )
