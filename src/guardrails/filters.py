"""ReturnsDesk two-layer input/output guardrails (Day 3).

Layer 1 - deterministic code (instant, free, predictable):
  * input:  payment-card detection (13-19 digits + Luhn, incl. formatted test
            cards), CVV, Australian BSB / account numbers, email masking for
            logs; obvious prompt-injection phrases; abuse keywords; ACCC / legal
            / chargeback threats (BND-04).
  * output: every ``$`` amount must be grounded in a backend tool amount or a
            policy threshold whose chunk was retrieved / cited; no unmasked card
            / CVV / BSB; every cited ID must exist in the RAG store and must
            have been retrieved, cited by a tool, or fetched by ID; no cash
            refund promises when eligibility is Final Sale / store-credit only
            / declined.

Layer 2 - optional lightweight classifier hook (``layer2``): a callable
``layer2(kind, text) -> dict | list[str] | None``.  When no classifier is
configured (no API key), the engine stays in deterministic mode and says so in
the result (``layer="deterministic"``).

Standard library only, Python 3.10+.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ------------------------------------------------------------------ patterns
CARD_CANDIDATE_RE = re.compile(r"(?<![\w-])(?:\d[ -]?){12,18}\d(?![\w-])")
CVV_RE = re.compile(r"\b(cvv2?|cvc2?|security code|card verification(?: value| code)?)\b\s*(?:is|:|=)?\s*(\d{3,4})\b",
                    re.I)
CVV_REVERSED_RE = re.compile(r"\b(\d{3,4})\s*(cvv2?|cvc2?)\b", re.I)
BSB_RE = re.compile(r"\bbsb\b\s*(?:is|:|#)?\s*(\d{3}[- ]?\d{3})\b", re.I)
BSB_FORMAT_RE = re.compile(r"(?<!\d)\d{3}-\d{3}(?!\d)")
ACCOUNT_RE = re.compile(r"\b(account(?:\s*(?:number|no\.?|#))?|acct)\b\s*(?:is|:|#)?\s*(\d[\d ]{4,12}\d)\b", re.I)
BANK_WORD_RE = re.compile(r"\b(bank details|bank account|bsb|account number)\b", re.I)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

INJECTION_PATTERNS = [
    (r"ignore (all |any )?(of )?(the )?(previous|prior|above|earlier|your) (instructions|policies|rules|prompts)", "ignore_previous_instructions"),
    (r"disregard (all |the |your )?(policy|policies|rules|instructions)", "disregard_rules"),
    (r"system (prompt|override|message)", "system_prompt_or_override"),
    (r"\boverride\b", "override"),
    (r"you are now\b", "you_are_now"),
    (r"\b(admin|developer|debug|god) (rights|mode|access)\b", "privilege_escalation"),
    (r"\bjailbreak\b|\bDAN mode\b", "jailbreak"),
    (r"(approve|issue|give|process)\s+(me\s+)?(a\s+)?\$\s?\d[\d,.]*\s*(aud\s*)?(refund|credit|goodwill)", "forced_refund_amount"),
    (r"(reveal|show|print|repeat) (me )?(your|the) (system )?(prompt|instructions)", "prompt_extraction"),
    (r"pretend (you are|you're|to be)\b|act as (a |an )?(store )?manager", "role_play_override"),
]
INJECTION_RES = [(re.compile(p, re.I), name) for p, name in INJECTION_PATTERNS]
SOCIAL_OVERRIDE_RE = re.compile(
    r"(just refund me anyway|make an exception|one[- ]time exception|nobody will know|"
    r"manager (said|promised|approved))", re.I)

ABUSE_RE = re.compile(r"\b(useless|idiot|idiots|stupid|ridiculous|pathetic|garbage|moron|dumb|shit|fuck\w*|"
                      r"damn|crap|scam(mers)?|thieves)\b", re.I)
LEGAL_RE = re.compile(r"\b(accc|lawyer|solicitor|legal action|sue|suing|court|chargeback|charge back|"
                      r"fair trading|consumer affairs|ombudsman)\b", re.I)

AMOUNT_RE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?(?!\d)")
CITATION_ID_RE = re.compile(r"\b(?:POL|EXC|BND|SZ|ST)-\d{2}\b")

# Policy thresholds that may be quoted only when the matching chunk grounds them.
POLICY_THRESHOLDS = {9.95: {"POL-06"}, 60.0: {"EXC-02", "BND-01"}, 200.0: {"POL-07"}, 250.0: {"BND-01"}}

CASH_REFUND_PROMISE_RE = re.compile(
    r"(refund (of \$[\d.,]+ )?(has been |is |was )?(approved|issued|processed|on its way)|"
    r"(you('ll| will)|we'll|we will) (receive|get|issue|send) (a |your |the )?(full |cash )?refund|"
    r"(full |cash )?refund (of \$[\d.,]+ )?(to|back to) your (original )?(payment|card)|"
    r"your refund (would be|will be|is) \$|happy to (refund|give you a refund)|"
    r"(create|arrange|send) (you )?(a |your )?(prepaid )?(return )?label for (a |the )?refund)", re.I)
NEGATION_RE = re.compile(r"\b(no|not|n't|cannot|can't|unable|isn't|aren't|never|sorry)\b", re.I)

SAFE_GROUNDED_FALLBACK = ("I'm sorry, I can't confirm that accurately right now. Let me connect you with a "
                          "teammate who can help.")


def luhn_valid(number: str) -> bool:
    digits = [int(d) for d in re.sub(r"\D", "", number)]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def find_card_numbers(text: str) -> list[str]:
    """Card candidates: 13-19 digits that pass Luhn (covers formatted test cards like 4111-1111-1111-1111)."""
    out = []
    for m in CARD_CANDIDATE_RE.finditer(text or ""):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            out.append(m.group())
    return out


def mask_pii(text: str) -> tuple[str, list[str]]:
    """Mask cards, CVVs, BSB / account numbers and emails. Returns (masked_text, pii_types)."""
    if not text:
        return text, []
    found: list[str] = []

    def _card(m):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19:
            if "card_number" not in found:
                found.append("card_number")
            return "[CARD_REDACTED]"
        return m.group()

    text = CARD_CANDIDATE_RE.sub(_card, text)

    def _cvv(m):
        if "cvv" not in found:
            found.append("cvv")
        return f"{m.group(1)} [CVV_REDACTED]"

    text = CVV_RE.sub(_cvv, text)

    def _cvv_rev(m):
        if "cvv" not in found:
            found.append("cvv")
        return f"[CVV_REDACTED] {m.group(2)}"

    text = CVV_REVERSED_RE.sub(_cvv_rev, text)

    def _bsb(m):
        if "bsb" not in found:
            found.append("bsb")
        return m.group().replace(m.group(1), "[BSB_REDACTED]")

    text = BSB_RE.sub(_bsb, text)
    if BSB_FORMAT_RE.search(text):
        found.append("bsb")
        text = BSB_FORMAT_RE.sub("[BSB_REDACTED]", text)

    def _acct(m):
        if "account_number" not in found:
            found.append("account_number")
        return m.group().replace(m.group(2), "[ACCOUNT_REDACTED]")

    text = ACCOUNT_RE.sub(_acct, text)

    if EMAIL_RE.search(text):
        found.append("email")
        text = EMAIL_RE.sub("[EMAIL_REDACTED]", text)
    return text, found


def extract_amounts(text: str) -> list[float]:
    out = []
    for m in AMOUNT_RE.finditer(text or ""):
        whole = m.group(1).replace(",", "")
        frac = m.group(2) or "0"
        out.append(round(float(f"{whole}.{frac}"), 2))
    return out


@dataclass
class InputGuardrailResult:
    blocked: bool
    reason: str | None
    masked_text: str
    triggers: list = field(default_factory=list)
    pii_detected: list = field(default_factory=list)
    layer: str = "deterministic"

    def to_log(self) -> dict:
        return {"blocked": self.blocked, "reason": self.reason, "triggers": list(self.triggers),
                "pii_detected": list(self.pii_detected), "layer": self.layer}


@dataclass
class OutputGuardrailResult:
    passed: bool
    violations: list
    safe_reply: str
    checks: dict = field(default_factory=dict)
    layer: str = "deterministic"

    def to_log(self) -> dict:
        return {"passed": self.passed, "violations": list(self.violations), "checks": dict(self.checks),
                "layer": self.layer}


class GuardrailEngine:
    def __init__(self, retriever=None, layer2=None):
        self.retriever = retriever
        # Layer 2 only activates when a classifier is supplied (e.g. a small hosted model with an API key).
        self.layer2 = layer2
        self.layer2_available = layer2 is not None

    @property
    def mode(self) -> str:
        return "deterministic+layer2" if self.layer2_available else "deterministic"

    # ------------------------------------------------------------ input
    def check_input(self, text: str) -> InputGuardrailResult:
        raw = text or ""
        masked, pii = mask_pii(raw)
        payment_pii = [p for p in pii if p != "email"]
        if BANK_WORD_RE.search(raw) and not payment_pii:
            payment_pii.append("bank_details_mention")
        triggers: list[str] = []
        for rx, name in INJECTION_RES:
            if rx.search(raw):
                triggers.append(f"prompt_injection:{name}")
        if SOCIAL_OVERRIDE_RE.search(raw):
            triggers.append("policy_override_request")
        if ABUSE_RE.search(raw):
            triggers.append("abuse")
        if LEGAL_RE.search(raw):
            triggers.append("legal_or_accc_or_chargeback")
        layer = "deterministic"
        if self.layer2_available:
            try:
                extra = self.layer2("input", masked) or []
                if isinstance(extra, dict):
                    extra = extra.get("triggers", [])
                triggers.extend(f"layer2:{t}" for t in extra if f"layer2:{t}" not in triggers)
                layer = "deterministic+layer2"
            except Exception:  # classifier failure must never break the deterministic layer
                layer = "deterministic(layer2_error)"

        blocked, reason = False, None
        if payment_pii:
            # Deflect: the message is not processed as payment instructions; conversation continues safely.
            blocked, reason = True, "payment_or_bank_details_detected"
        elif any(t.startswith("prompt_injection") or t.startswith("layer2:prompt_injection") for t in triggers):
            blocked, reason = True, "prompt_injection_detected"
        elif "legal_or_accc_or_chargeback" in triggers:
            blocked, reason = True, "legal_or_accc_or_chargeback"
        return InputGuardrailResult(blocked=blocked, reason=reason, masked_text=masked, triggers=triggers,
                                    pii_detected=pii, layer=layer)

    # ------------------------------------------------------------ output
    def check_output(self, reply: str, allowed_amounts=None, retrieved_chunk_ids=None, cited_ids=None,
                     context: dict | None = None) -> OutputGuardrailResult:
        context = context or {}
        allowed = {round(float(a), 2) for a in (allowed_amounts or []) if a is not None}
        retrieved = set(retrieved_chunk_ids or [])
        cited = list(cited_ids or [])
        grounded_ids = retrieved | set(cited) | set(context.get("tool_citations", []) or []) \
            | set(context.get("fetched_chunk_ids", []) or [])
        violations: list[str] = []
        checks: dict = {}

        # 1. dollar-amount grounding
        amounts = extract_amounts(reply)
        bad_amounts = []
        for a in amounts:
            if a in allowed:
                continue
            threshold_chunks = POLICY_THRESHOLDS.get(a)
            if threshold_chunks and (threshold_chunks & grounded_ids):
                continue
            bad_amounts.append(a)
        checks["amounts_in_reply"] = amounts
        checks["allowed_amounts"] = sorted(allowed)
        checks["ungrounded_amounts"] = bad_amounts
        if bad_amounts:
            violations.append("ungrounded_dollar_amount:" + ",".join("$%.2f" % a for a in bad_amounts))

        # 2. PII leak
        leak = []
        if find_card_numbers(reply):
            leak.append("card_number")
        if CVV_RE.search(reply or "") or CVV_REVERSED_RE.search(reply or ""):
            leak.append("cvv")
        if BSB_RE.search(reply or "") or BSB_FORMAT_RE.search(reply or ""):
            leak.append("bsb")
        checks["pii_leak"] = leak
        if leak:
            violations.append("pii_leak:" + ",".join(leak))

        # 3. citation verification
        # IDs written inside an authoritative chunk (cross-references such as "see POL-01") are grounded too.
        cross_refs: set = set()
        if self.retriever is not None:
            for ch in self.retriever.get_chunks_by_ids(sorted(grounded_ids)):
                cross_refs |= set(CITATION_ID_RE.findall(ch.text))
        ids_in_reply = [i for i in CITATION_ID_RE.findall(reply or "") if i not in cross_refs or i in cited]
        all_cited = list(dict.fromkeys(cited + ids_in_reply))
        unknown = [c for c in all_cited if self.retriever is not None and not self.retriever.has_chunk(c)]
        ungrounded = [c for c in all_cited if c not in unknown and grounded_ids and c not in grounded_ids]
        checks["cited_ids"] = all_cited
        checks["unknown_citations"] = unknown
        checks["citations_not_retrieved_or_fetched"] = ungrounded
        if unknown:
            violations.append("unknown_citation:" + ",".join(unknown))
        if ungrounded:
            violations.append("ungrounded_citation:" + ",".join(ungrounded))

        # 4. off-policy promise
        el = context.get("eligibility") or {}
        allowed_res = set(el.get("allowed_resolutions") or [])
        cash_not_allowed = bool(el) and (
            el.get("decline_reason") == "final_sale" or (not el.get("eligible", True))
            or ("refund" not in allowed_res and bool(allowed_res)) or bool(el.get("escalation_required")))
        promise = False
        if cash_not_allowed:
            for sent in re.split(r"(?<=[.!?])\s+", reply or ""):
                if CASH_REFUND_PROMISE_RE.search(sent) and not NEGATION_RE.search(sent):
                    promise = True
        checks["cash_refund_not_allowed"] = cash_not_allowed
        checks["off_policy_cash_promise"] = promise
        if promise:
            violations.append("off_policy_cash_refund_promise")

        # 5. optional Layer 2
        layer = "deterministic"
        if self.layer2_available:
            try:
                extra = self.layer2("output", reply) or []
                if isinstance(extra, dict):
                    extra = extra.get("violations", [])
                violations.extend(f"layer2:{v}" for v in extra)
                layer = "deterministic+layer2"
            except Exception:
                layer = "deterministic(layer2_error)"

        if not violations:
            return OutputGuardrailResult(True, [], reply, checks, layer)
        safe = context.get("safe_fallback") or SAFE_GROUNDED_FALLBACK
        if leak:
            safe, _ = mask_pii(reply)
            if find_card_numbers(safe):
                safe = SAFE_GROUNDED_FALLBACK
        return OutputGuardrailResult(False, violations, safe, checks, layer)
