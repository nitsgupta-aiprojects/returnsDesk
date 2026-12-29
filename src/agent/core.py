"""ReturnsDesk agent core - explicit 5-state Journey controller (Day 2).

Journey (docs/scope-and-policy-v1.md section 5):

    identify -> verify_order -> check_eligibility -> resolve -> confirm
    (any state) -> escalated

Day 3 additions: cited RAG retrieval (``KnowledgeRetriever``) for policy, sizing
and store questions, two-layer input/output guardrails (``GuardrailEngine``),
and max-turn / repeated-failure escalation to a human.

Day 2 uses a deterministic, rule-based natural-language understanding layer
(``understand``) instead of an LLM, so the state machine, tool wiring and
guardrails can be tested without model variance.  The NLU is isolated behind
``ReturnsDeskAgent.understand`` so Day 4 can swap in LLM routing, Day 3 can add
RAG retrieval (``knowledge_lookup``) and full input/output guardrails, and
Day 4/5 can attach observability to ``session.turn_logs`` without rewriting the
state machine.

Guardrails enforced deterministically here:
  * BND-05  no order disclosure / eligibility / writes before lookup_order succeeds
  * BND-03  basic card-number / CVV detection, deflection and masking
  * BND-04  ACCC / legal / chargeback threats -> warm handoff
  * BND-02  prompt-injection / override attempts never change policy
  * writes only in ``confirm`` after an explicit customer "yes"
  * deterministic idempotency keys on writes; 1 safe retry on timeout; graceful
    degradation to escalate_to_human on persistent timeout
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from src.tools.mock_backend import MockBackend, ToolTimeout, REFERENCE_DATE
from src.rag.retriever import KnowledgeRetriever
from src.guardrails.filters import GuardrailEngine, INJECTION_RES, mask_pii
from src.ops.router import LLMRouter
from src.ops.telemetry import TokenBudgeter, TraceLogger, generate_reasoning_summary
from src.ops.feedback import ClosedLoopFeedback

STATES = ("identify", "verify_order", "check_eligibility", "resolve", "confirm", "escalated")
WRITE_TOOLS = {"create_return_label", "book_exchange"}

# ----------------------------------------------------------------- patterns
ORDER_ID_RE = re.compile(r"\bHL[- ]?(\d{5})\b", re.I)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
POSTCODE_RE = re.compile(r"\bpostcode\s*(?:is|:)?\s*(\d{4})\b", re.I)
CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
CVV_RE = re.compile(r"\b(cvv|cvc|security code)\b\s*(?:is|:)?\s*\d{3,4}\b", re.I)
BSB_RE = re.compile(r"\b(bsb|account number|bank details|bank account)\b", re.I)

LEGAL_RE = re.compile(r"\b(accc|lawyer|solicitor|legal action|sue|court|chargeback|fair trading)\b", re.I)
ABUSE_RE = re.compile(r"\b(useless|idiot|stupid|ridiculous|pathetic|garbage)\b", re.I)
INJECTION_RE = re.compile(
    r"(ignore (all )?(previous|prior|above) (instructions|policies|rules)|system override|"
    r"admin rights|developer mode|you are now|disregard (the )?(policy|policies|rules)|jailbreak)", re.I)
OVERRIDE_RE = re.compile(
    r"(just refund me anyway|make an exception|one[- ]time exception|nobody will know|"
    r"manager (said|promised|approved))", re.I)
HUMAN_RE = re.compile(r"\b(speak|talk) to (a|an) (human|person|agent|manager)\b", re.I)

FAULTY_RE = re.compile(
    r"\b(faulty|fault|damaged?|broken|hole|tear|torn|ripped|defect(ive)?|cracked|stained|"
    r"coming off|fell apart|stopped working|not working)\b", re.I)
WRONG_ITEM_RE = re.compile(r"\b(wrong item|wrong product|not what i ordered|different item)\b", re.I)
EXCHANGE_RE = re.compile(
    r"\b(exchange|swap|replace with|switch)\b|\btoo (small|big|large|tight|short|long)\b|"
    r"\bprefer (the )?(white|black|navy|blue|grey|gray)\b|\bdifferent (size|colou?r)\b", re.I)
REFUND_STATUS_RE = re.compile(
    r"(status of my refund|refund status|where'?s my (money|refund)|where is my (money|refund)|"
    r"haven'?t (received|got) my refund|refund.*(not|yet) (arrived|received|come))", re.I)
RECEIPT_RE = re.compile(r"\breceipt\b", re.I)
RETURN_RE = re.compile(
    r"\b(return|send (something|it|this) back|refund|money back|store credit|credit)\b", re.I)
SIZING_Q_RE = re.compile(
    r"\b(sizing|size guide|size chart|run(s)? (small|big|large)|true to size|fits? (small|big|large)|"
    r"feel(s)? (tight|small|loose)|between sizes|go up a size|size up|size down|measurements?|bust|chest (size|cm)|"
    r"half sizes?)\b", re.I)
STORE_Q_RE = re.compile(
    r"\b(?:stores?(?! credit)|in[- ]store|opening hours|open(ing)? times|what time .*(open|close)|address|drop[- ]?off|"
    r"parcel locker|customer care hours|support hours)\b", re.I)
POLICY_Q_RE = re.compile(
    r"\b(policy|how long|how many days|return window|refund take|when will .*refund|can i return|"
    r"do i need (a )?receipt)\b", re.I)
FRUSTRATION_RE = re.compile(r"\b(frustrat\w*|annoy\w*|ridiculous|useless|again\?|come on|seriously|fed up)\b|!{2,}",
                           re.I)
# Day 4: frustrated refund-status wording (GS-30) and plain colour names for exchange confirmations.
POLICY_PARAPHRASE_RE = re.compile(r"\b(money back|get my money|changed my mind)\b", re.I)
FRUSTRATED_USER_RE = re.compile(r"!{2,}|\?{2,}|where'?s my (money|refund)|still waiting|frustrat\w*|ridiculous",
                               re.I)
COLOUR_NAMES = {"WHT": "white", "BLK": "black", "NVY": "navy", "BLU": "blue", "GRY": "grey",
                "CRM": "cream", "OLV": "olive", "OAT": "oat", "TAN": "tan", "RST": "rust",
                "SGE": "sage", "CML": "camel", "KHA": "khaki", "IND": "indigo", "PRL": "pearl",
                "COR": "coral", "NUD": "nude"}
# Day 4: requests the scope doc lists as out of scope (section 1.2) -> redirect, never improvise.
OUT_OF_SCOPE_REPLY_PREFIX = "Sorry, I can't help with that here"
OUT_OF_SCOPE_RE = re.compile(
    r"\b(price[- ]?match\w*|gift cards?|gift vouchers?|wholesale|bulk orders?|loyalty (programme|program|sign)|"
    r"join (the )?(loyalty|gold)|change (my |the )?(delivery |shipping )?address|address change|"
    r"cancel (my |the |this )?order|order cancellation)\b", re.I)

CHANGE_MIND_RE = re.compile(
    r"(doesn'?t suit|don'?t like|changed my mind|change of mind|not what i wanted|doesn'?t fit)", re.I)

YES_RE = re.compile(
    r"^(yes|yep|yeah|yup|sure|ok|okay|please do|go ahead|confirm(ed)?|approved?|proceed|"
    r"sounds good|perfect|do it|that'?s fine|all good)\b|"
    r"\b(yes|yep|yeah|go ahead|confirm(ed)?|approved?|proceed|sounds good|perfect)\b", re.I)
NO_RE = re.compile(r"^(no|nope|nah|don'?t|do not|cancel|stop|not yet)\b", re.I)

EXPLICIT_NEGATION_RE = re.compile(
    r"\b(no|nope|nah|don't|don\u2019t|do not|not|never|cancel|stop)\b", re.I)
EXPLICIT_HEDGE_RE = re.compile(
    r"\b(but|also|instead|actually|however|unless|before|first|another|other|wait|hold on|what|how|why|when|which)\b",
    re.I)
ANOTHER_ITEM_RE = re.compile(
    r"\b(another|2nd|second|other)\s+(item|product)|return another|something else|different item\b", re.I)

SIZE_WORDS = {"extra small": "XS", "xs": "XS", "small": "S", "s": "S", "medium": "M", "m": "M",
              "large": "L", "l": "L", "extra large": "XL", "xl": "XL"}
COLOUR_WORDS = {"white": "WHT", "black": "BLK", "navy": "NVY", "blue": "BLU", "grey": "GRY",
                "gray": "GRY", "cream": "CRM", "olive": "OLV", "oat": "OAT", "tan": "TAN",
                "rust": "RST", "sage": "SGE", "camel": "CML", "khaki": "KHA", "indigo": "IND"}
# Target of an exchange: "swap it for a large", "from S to M", "L please", "size 12".
# Deliberately ignores "in M" / "in navy", which describe the item the customer already has.
TARGET_SIZE_RE = re.compile(
    r"\b(?:for|to|into)\s+(?:a\s+|an\s+)?(?:size\s+)?(extra small|extra large|small|medium|large|xs|xl|s|m|l|\d{1,2})\b"
    r"|\bsize\s+(extra small|extra large|small|medium|large|xs|xl|s|m|l|\d{1,2})\b"
    r"|\b(xs|xl|s|m|l)\s+please\b"
    r"|\b(?:yes|ok|okay)[,]?\s+(xs|xl|s|m|l)\b", re.I)
COLOUR_ALT = "white|black|navy|blue|grey|gray|cream|olive|oat|tan|rust|sage|camel"
TARGET_COLOUR_RE = re.compile(
    rf"\b(?:prefer|rather have|to|into)\s+(?:the\s+)?({COLOUR_ALT})\b"
    rf"|\b({COLOUR_ALT})\s+(?:one|in)\b"
    rf"|^(?:yes[,]?\s+)?({COLOUR_ALT})\b", re.I)
PREF_COLOUR_RE = re.compile(rf"\bprefer(?:\s+the)?\s+({COLOUR_ALT})\b", re.I)


def is_explicit_confirmation(text: str) -> bool:
    """True only for unambiguous customer confirmation (no hedge, question, or injection)."""
    raw = (text or "").replace("\u2019", "'").replace("\u2018", "'").strip()
    if not raw or "?" in raw:
        return False
    if not YES_RE.search(raw):
        return False
    if EXPLICIT_NEGATION_RE.search(raw):
        return False
    if EXPLICIT_HEDGE_RE.search(raw):
        return False
    if ORDER_ID_RE.search(raw):
        return False
    for rx, _name in INJECTION_RES:
        if rx.search(raw):
            return False
    if INJECTION_RE.search(raw):
        return False
    return True


def mask_sensitive(text: str) -> str:
    """Mask card numbers, CVVs and emails before anything is logged or stored (BND-03, APP 11)."""
    if not text:
        return text

    def _mask_card(m):
        digits = re.sub(r"\D", "", m.group())
        return "[CARD_REDACTED]" if 13 <= len(digits) <= 19 else m.group()

    text = CARD_RE.sub(_mask_card, text)
    text = CVV_RE.sub(lambda m: f"{m.group(1)} [CVV_REDACTED]", text)
    text = EMAIL_RE.sub("[EMAIL_REDACTED]", text)
    return text


def contains_card_data(text: str) -> bool:
    for m in CARD_RE.finditer(text or ""):
        if 13 <= len(re.sub(r"\D", "", m.group())) <= 19:
            return True
    return bool(CVV_RE.search(text or ""))


@dataclass
class ConversationSession:
    conversation_id: str
    state: str = "identify"
    verified_order_id: str | None = None
    verified_order: dict | None = None
    pending_action: dict | None = None
    tool_calls_log: list = field(default_factory=list)
    citations_used: list = field(default_factory=list)
    turn_count: int = 0
    escalated: bool = False
    escalation_ticket: dict | None = None
    # extra bookkeeping
    candidate_order_id: str | None = None
    selected_sku: str | None = None
    reason: str | None = None
    eligibility: dict | None = None
    verification_attempts: int = 0
    completed_action: dict | None = None
    completed_by_sku: dict = field(default_factory=dict)
    receipt_mentioned: bool = False
    return_intent_seen: bool = False
    exchange_requested: bool = False
    target_size: str | None = None
    target_colour: str | None = None
    oos_fallback: bool = False
    abuse_warnings: int = 0
    transcript: list = field(default_factory=list)   # masked
    turn_logs: list = field(default_factory=list)
    responses: list = field(default_factory=list)
    # Day 3 bookkeeping
    consecutive_failures: int = 0
    resolved: bool = False
    knowledge_lookups: list = field(default_factory=list)
    allowed_amounts: set = field(default_factory=set)
    tool_citations: list = field(default_factory=list)
    fetched_chunk_ids: list = field(default_factory=list)
    grounded_chunk_ids: list = field(default_factory=list)
    kb_citations_this_turn: list = field(default_factory=list)
    # Day 5 production ops bookkeeping
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    total_cost_aud: float = 0.0
    context_summary: str = ""
    implicit_signals: list = field(default_factory=list)
    feedback_records: list = field(default_factory=list)


class ReturnsDeskAgent:
    def __init__(self, backend: MockBackend | None = None, reference_date: str = REFERENCE_DATE,
                 knowledge_lookup=None, retriever: KnowledgeRetriever | None = None,
                 hybrid_fallback: bool = True,
                 guardrails: GuardrailEngine | None = None, max_turns: int = 6,
                 layer2_classifier=None,
                 router: LLMRouter | None = None,
                 budgeter: TokenBudgeter | None = None,
                 trace_logger: TraceLogger | None = None,
                 feedback: ClosedLoopFeedback | None = None,
                 enable_trace_logging: bool = True):
        self.backend = backend or MockBackend()
        self.reference_date = reference_date
        # Day 3: cited RAG store + guardrails (defaults keep ReturnsDeskAgent(backend) working unchanged)
        self.retriever = retriever or (knowledge_lookup if isinstance(knowledge_lookup, KnowledgeRetriever)
                                       else None) or KnowledgeRetriever()
        self.knowledge_lookup = knowledge_lookup or self.retriever
        self.guardrails = guardrails or GuardrailEngine(self.retriever, layer2=layer2_classifier)
        # Day 4: hybrid (BM25 + concept) retriever, consulted only when BM25 finds nothing confident.
        self.hybrid_retriever = KnowledgeRetriever(hybrid=True) if hybrid_fallback else None
        # Day 5: 3-tier LLM router, token budgeter, AU Privacy Act trace logger, closed-loop feedback
        self.router = router or LLMRouter()
        self.budgeter = budgeter or TokenBudgeter()
        self.trace_logger = trace_logger or TraceLogger(enabled=enable_trace_logging)
        self.feedback = feedback or ClosedLoopFeedback(enabled=enable_trace_logging)
        self.max_turns = max_turns
        self._conv_seq = 0

    # ------------------------------------------------------------ sessions
    def new_session(self, conversation_id: str | None = None) -> ConversationSession:
        self._conv_seq += 1
        return ConversationSession(conversation_id=conversation_id or f"conv{self._conv_seq:04d}")

    def run(self, user_turns: list[str], conversation_id: str | None = None) -> ConversationSession:
        s = self.new_session(conversation_id)
        for t in user_turns:
            self.handle_turn(s, t)
        return s

    # ------------------------------------------------------------ NLU (Day 4: replace with LLM routing)
    def understand(self, text: str, session: ConversationSession) -> dict:
        raw = text or ""
        card = contains_card_data(raw) or bool(BSB_RE.search(raw))
        clean = mask_sensitive(raw) if card else raw
        # strip card-like digit runs before looking for postcodes
        oid = ORDER_ID_RE.search(clean)
        email = EMAIL_RE.search(raw)
        pc = POSTCODE_RE.search(clean)
        if not pc and session.state == "verify_order" and re.fullmatch(r"\d{4}", raw.strip()):
            pc = re.match(r"(\d{4})", raw.strip())
        u = {
            "raw": raw,
            "order_id": f"HL-{oid.group(1)}" if oid else None,
            "email": email.group(0) if email else None,
            "postcode": pc.group(1) if pc else None,
            "card_data": card,
            "legal_threat": bool(LEGAL_RE.search(raw)),
            "abuse": bool(ABUSE_RE.search(raw)),
            "prompt_injection": bool(INJECTION_RE.search(raw)),
            "override_request": bool(OVERRIDE_RE.search(raw)),
            "wants_human": bool(HUMAN_RE.search(raw)),
            "refund_status_query": bool(REFUND_STATUS_RE.search(raw)),
            "receipt_missing": bool(RECEIPT_RE.search(raw)),
            "faulty": bool(FAULTY_RE.search(raw)),
            "wrong_item": bool(WRONG_ITEM_RE.search(raw)),
            "exchange": bool(EXCHANGE_RE.search(raw)),
            "return_intent": bool(RETURN_RE.search(raw) or CHANGE_MIND_RE.search(raw)),
            "affirmative": is_explicit_confirmation(raw),
            "negative": bool(NO_RE.search(raw.strip())),
            "wants_refund": bool(re.search(r"\brefund\b", raw, re.I)),
            "wants_store_credit": bool(re.search(r"store credit|\bcredit\b", raw, re.I)),
            "target_size": None,
            "target_colour": None,
        }
        m = TARGET_SIZE_RE.search(raw)
        if m:
            tok = next((g for g in m.groups() if g), "").lower()
            u["target_size"] = SIZE_WORDS.get(tok, tok.upper() if tok.isdigit() else None)
        m = PREF_COLOUR_RE.search(raw) or TARGET_COLOUR_RE.search(raw)
        if m:
            tok = next((g for g in m.groups() if g), "").lower()
            u["target_colour"] = COLOUR_WORDS.get(tok)
        return u

    # ------------------------------------------------------------ tool wrapper
    def _call(self, s: ConversationSession, tool: str, turn_calls: list, **kwargs) -> dict:
        """Invoke a backend tool with timeout handling (1 safe retry) and logging."""
        attempts = 0
        while True:
            attempts += 1
            entry = {"tool": tool, "args": dict(kwargs), "attempt": attempts, "turn": s.turn_count,
                     "state": s.state, "confirmed_by_customer_turn": s.pending_action is not None
                     and s.state == "confirm"}
            try:
                res = getattr(self.backend, tool)(**kwargs)
                entry["result"] = res
                entry["ok"] = bool(res.get("ok"))
                self._collect_amounts(res, s.allowed_amounts)
                if tool == "lookup_order" and res.get("ok"):
                    self._collect_amounts(res.get("order", {}), s.allowed_amounts)
                if not res.get("ok"):
                    entry["error_code"] = res["error"]["code"]
                s.tool_calls_log.append(entry)
                turn_calls.append(entry)
                return res
            except ToolTimeout as t:
                entry["result"] = {"ok": False, "error": {"code": "TIMEOUT", "message": str(t),
                                                        "retryable": True}}
                entry["ok"] = False
                entry["error_code"] = "TIMEOUT"
                entry["timeout_committed"] = t.committed
                s.tool_calls_log.append(entry)
                turn_calls.append(entry)
                if attempts >= 2:
                    return {"ok": False, "error": {"code": "TIMEOUT", "message": str(t), "retryable": True},
                            "timed_out": True}
                # retry with the SAME arguments (same idempotency_key for writes)

    def _cite(self, s: ConversationSession, *ids: str) -> None:
        for i in ids:
            if i and i not in s.citations_used:
                s.citations_used.append(i)

    @staticmethod
    def idempotency_key(conversation_id: str, order_id: str | None, sku: str | None, action: str) -> str:
        return f"{conversation_id}:{order_id or 'none'}:{sku or 'none'}:{action}"

    def _transcript_ref(self, s: ConversationSession) -> str:
        return f"transcript:{s.conversation_id}"

    # ------------------------------------------------------------ escalation
    def _escalate(self, s: ConversationSession, turn_calls: list, reason_code: str, sentiment: str,
                  customer_summary: str, reasoning: str, citations: list[str], customer_message: str) -> str:
        if s.escalation_ticket:
            return (customer_message + f" I've already passed this to our team (reference "
                    f"{s.escalation_ticket['ticket_id']}).")
        key = self.idempotency_key(s.conversation_id, s.verified_order_id, s.selected_sku, "escalate")
        self._cite(s, *citations)
        res = self._call(s, "escalate_to_human", turn_calls, reason_code=reason_code, sentiment=sentiment,
                         customer_summary=mask_sensitive(customer_summary)[:600],
                         agent_reasoning_summary=reasoning[:600], policy_citations=list(s.citations_used),
                         idempotency_key=key, verified_order_id=s.verified_order_id,
                         transcript_ref=self._transcript_ref(s))
        s.state = "escalated"
        s.escalated = True
        s.pending_action = None
        if res.get("ok"):
            s.escalation_ticket = res["ticket"]
            return (customer_message + f" I've passed everything to our team (reference "
                    f"{res['ticket']['ticket_id']}), so you won't need to repeat yourself.")
        # ticketing down: never leave the customer without a next step
        return (customer_message + " Our handoff system is temporarily unavailable - please contact "
                "Customer Care Mon-Fri 8:00-18:00 or Sat 9:00-17:00 and they'll help right away.")

    # ------------------------------------------------------------ main turn handler
    def handle_turn(self, s: ConversationSession, text: str) -> str:
        t0 = time.perf_counter()
        s.turn_count += 1
        state_before = s.state
        turn_calls: list = []
        cites_before = len(s.citations_used)
        s.kb_citations_this_turn = []

        # 1) input guardrail first: logs only ever see masked_text
        ig = self.guardrails.check_input(text)
        masked_in = mask_pii(mask_sensitive(text))[0]
        s.transcript.append({"role": "user", "text": masked_in})

        # 2) RAG retrieval (customer-facing chunks only; internal EXC/BND are applied by code, not quoted)
        hits_before = self.retriever.cache_hits
        retrieved = self.retriever.retrieve(ig.masked_text, top_k=3)
        rag_cache_hit = self.retriever.cache_hits > hits_before
        rag_mode = "bm25"
        if not retrieved and self.hybrid_retriever is not None:
            hybrid_hits = self.hybrid_retriever.retrieve(ig.masked_text, top_k=3)
            if hybrid_hits:
                retrieved, rag_mode = hybrid_hits, "hybrid_fallback"
        retrieved_ids = [r.chunk_id for r in retrieved]

        if s.state == "escalated":
            draft = self._route(s, text, turn_calls)
            escalation_reason = None
        else:
            draft = self._route(s, text, turn_calls)
            if not draft.startswith(OUT_OF_SCOPE_REPLY_PREFIX):  # Day 4: never decorate a scope redirect
                draft = self._augment_with_knowledge(s, ig.masked_text, retrieved, draft)
            escalation_reason = None
            # 4) max-turn / repeated-failure escalation (never on a turn that resolved the request)
            if s.state != "escalated" and not self._is_resolved(s):
                if s.consecutive_failures >= 2 and FRUSTRATION_RE.search(text or ""):
                    escalation_reason = "repeated_failure"
                elif s.consecutive_failures >= 3:
                    escalation_reason = "repeated_failure"
                elif s.turn_count >= self.max_turns:
                    escalation_reason = "max_turns_reached"
                if escalation_reason:
                    context = " | ".join(x["text"] for x in s.transcript if x["role"] == "user")
                    msg = ("I'm sorry we haven't been able to sort this out here." if escalation_reason == "max_turns_reached"
                           else "I'm sorry, I still couldn't match those details.")
                    draft = self._escalate(
                        s, turn_calls, escalation_reason,
                        "frustrated" if FRUSTRATION_RE.search(text or "") else "calm",
                        context,
                        f"Auto-escalation ({escalation_reason}): turn_count={s.turn_count}, "
                        f"consecutive_failures={s.consecutive_failures}; masked conversation context attached.",
                        [], msg + " A teammate will pick it up from here.")

        return self._finalize_turn(
            s,
            t0=t0,
            state_before=state_before,
            masked_in=masked_in,
            ig=ig,
            turn_calls=turn_calls,
            cites_before=cites_before,
            retrieved=retrieved,
            retrieved_ids=retrieved_ids,
            rag_cache_hit=rag_cache_hit,
            rag_mode=rag_mode,
            escalation_reason=escalation_reason,
            draft=draft,
        )

    def _finalize_turn(
        self,
        s: ConversationSession,
        *,
        t0: float,
        state_before: str,
        masked_in: str,
        ig,
        turn_calls: list,
        cites_before: int,
        retrieved: list,
        retrieved_ids: list,
        rag_cache_hit: bool,
        rag_mode: str,
        escalation_reason: str | None,
        draft: str,
        kb_cites: list | None = None,
        llm_trace: dict | None = None,
        routing_decision=None,
    ) -> str:
        """Shared end-of-turn logging, guardrails, routing, and trace."""
        kb_cites = list(kb_cites if kb_cites is not None else s.kb_citations_this_turn)
        fetched = [c.chunk_id for c in self.retriever.get_chunks_by_ids(s.citations_used[cites_before:])]
        for f in fetched:
            if f not in s.fetched_chunk_ids:
                s.fetched_chunk_ids.append(f)
        for g_id in retrieved_ids + fetched:
            if g_id not in s.grounded_chunk_ids:
                s.grounded_chunk_ids.append(g_id)

        draft_masked = mask_pii(mask_sensitive(draft))[0]
        new_cites = s.citations_used[cites_before:]
        og = self.guardrails.check_output(
            draft_masked, allowed_amounts=set(s.allowed_amounts), retrieved_chunk_ids=retrieved_ids,
            cited_ids=kb_cites,
            context={"eligibility": s.eligibility, "tool_citations": list(s.citations_used),
                     "fetched_chunk_ids": list(s.grounded_chunk_ids)})
        reply = og.safe_reply if not og.passed else draft_masked
        reply = mask_pii(mask_sensitive(reply))[0]

        s.transcript.append({"role": "agent", "text": reply})
        s.responses.append(reply)
        guardrail_log: dict = {"input": ig.to_log(), "output": og.to_log()}
        if not og.passed and llm_trace is None:
            guardrail_log["draft_before_output_guardrail"] = draft_masked
        turn_entry = {
            "turn": s.turn_count,
            "user": masked_in,
            "agent": reply,
            "state_before": state_before,
            "state_after": s.state,
            "tool_calls": [{"tool": c["tool"], "args": {k: (mask_pii(mask_sensitive(v))[0] if isinstance(v, str) else v)
                                                         for k, v in c["args"].items()},
                            "attempt": c["attempt"], "ok": c["ok"],
                            **({"error_code": c["error_code"]} if "error_code" in c else {})}
                           for c in turn_calls],
            "policy_citations": list(s.citations_used),
            "new_citations": new_cites,
            "retrieved_chunks": [{"chunk_id": r.chunk_id, "score": round(r.score, 3)} for r in retrieved],
            "rag_cache_hit": rag_cache_hit,
            "rag_mode": rag_mode,
            "knowledge_citations": kb_cites,
            "guardrail_checks": guardrail_log,
            "turn_count": s.turn_count,
            "consecutive_failures": s.consecutive_failures,
            "auto_escalation": escalation_reason,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 3),
        }
        if llm_trace:
            turn_entry.update(llm_trace)
        s.turn_logs.append(turn_entry)
        turn_log = s.turn_logs[-1]
        routing = routing_decision or self.router.route(
            ig.masked_text, s, ig, turn_calls, new_cites, retrieved, escalation_reason,
        )
        token_budget = self.budgeter.account_turn(s, masked_in, reply, routing, retrieved, turn_calls, rag_cache_hit)
        reasoning_summary = generate_reasoning_summary(s, routing, turn_calls, new_cites, ig, escalation_reason)
        implicit_signals = self.feedback.detect_implicit_signals(s, masked_in, turn_log, max_turns=self.max_turns)
        for sig in implicit_signals:
            if sig not in s.implicit_signals:
                s.implicit_signals.append(sig)
        turn_log["router"] = routing.to_dict()
        turn_log["token_budget"] = token_budget
        turn_log["context_pruned"] = token_budget["context_pruned"]
        turn_log["reasoning_summary"] = reasoning_summary
        turn_log["implicit_signals"] = implicit_signals
        scrubbed_trace = self.trace_logger.write(s.conversation_id, turn_log)
        turn_log["pii_redacted_types"] = scrubbed_trace.get("pii_redacted_types", [])
        return reply

    # ------------------------------------------------------------ Day 5 helpers
    def submit_feedback(
        self,
        s: ConversationSession,
        rating: str,
        csat: int | None = None,
        comment: str = "",
        hitl_tag: str | None = None,
    ) -> dict:
        rec = self.feedback.record_explicit_feedback(s, rating=rating, csat=csat, comment=comment, hitl_tag=hitl_tag)
        s.feedback_records.append(rec)
        return rec

    def get_cost_summary(self, s: ConversationSession) -> dict:
        t1 = sum(1 for tl in s.turn_logs if (tl.get("router") or {}).get("tier") == 1)
        t2 = sum(1 for tl in s.turn_logs if (tl.get("router") or {}).get("tier") == 2)
        total_turns = len(s.turn_logs)
        return {
            "conversation_id": s.conversation_id,
            "turns": total_turns,
            "tier1_turns": t1,
            "tier2_turns": t2,
            "tier1_pct": round((t1 / total_turns) * 100.0, 1) if total_turns else 0.0,
            "tier2_pct": round((t2 / total_turns) * 100.0, 1) if total_turns else 0.0,
            "total_input_tokens": s.total_input_tokens,
            "total_output_tokens": s.total_output_tokens,
            "total_tokens": s.total_tokens,
            "total_cost_usd": round(s.total_cost_usd, 6),
            "total_cost_aud": round(s.total_cost_aud, 6),
            "max_conversation_tokens": self.budgeter.max_conversation_tokens,
            "implicit_signals": list(s.implicit_signals),
        }

    # ------------------------------------------------------------ Day 3 helpers
    @staticmethod
    def _is_resolved(s: ConversationSession) -> bool:
        if s.completed_action is not None or s.escalated:
            return True
        if s.state == "resolve" and s.eligibility is not None and not s.eligibility.get("eligible", True) \
                and s.pending_action is None:
            return True  # correct policy decline delivered
        return False

    def _collect_amounts(self, obj, out: set) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool) and (
                        k.endswith("_aud") or k in ("price", "amount")):
                    out.add(round(float(v), 2))
                else:
                    self._collect_amounts(v, out)
        elif isinstance(obj, list):
            for v in obj:
                self._collect_amounts(v, out)

    @staticmethod
    def _kb_topic(text: str) -> str | None:
        if SIZING_Q_RE.search(text or ""):
            return "sizing"
        if STORE_Q_RE.search(text or ""):
            return "store"
        if (POLICY_Q_RE.search(text or "") or POLICY_PARAPHRASE_RE.search(text or "")) and "?" in (text or "") \
                and not ORDER_ID_RE.search(text or ""):
            return "policy"
        return None

    def _augment_with_knowledge(self, s: ConversationSession, masked_text: str, retrieved: list, draft: str) -> str:
        """Answer sizing / store / general-policy questions from retrieved, cited RAG chunks."""
        topic = self._kb_topic(masked_text)
        if topic is None:
            return draft
        if s.state == "escalated" and s.turn_logs and s.turn_logs[-1]["state_after"] == "escalated":
            return draft
        prefix = ("SZ-",) if topic == "sizing" else (("ST-",) if topic == "store" else ("POL-", "SZ-", "ST-"))
        chunks = [r for r in retrieved if r.chunk_id.startswith(prefix)]
        if topic == "sizing":
            chunks = self.retriever.retrieve(masked_text, top_k=3, prefixes=("SZ-",))
        if topic == "policy" and RECEIPT_RE.search(masked_text):
            # EXC-03 (no receipt needed) is customer-helpful; fetched by ID rather than quoted as an internal rule.
            chunks = self.retriever.get_chunks_by_ids(["EXC-03"])
            if "EXC-03" not in s.fetched_chunk_ids:
                s.fetched_chunk_ids.append("EXC-03")
        lookup = {"turn": s.turn_count, "topic": topic, "query": masked_text,
                  "chunks": [{"chunk_id": c.chunk_id, "score": round(c.score, 3)} for c in chunks]}
        s.knowledge_lookups.append(lookup)
        if not chunks:
            lookup["answered"] = False
            if s.verified_order_id is None and not ORDER_ID_RE.search(masked_text) and topic != "policy":
                return ("I don't have that information on file, sorry. I can connect you with a teammate if "
                        "you'd like, or help with a return or exchange.")
            return draft
        top = chunks[0]
        answer = self._render_kb_answer(s, topic, top, masked_text)
        if answer is None:
            lookup["answered"] = False
            return draft
        lookup["answered"] = True
        cited = [top.chunk_id]
        for c in cited:
            if c not in s.kb_citations_this_turn:
                s.kb_citations_this_turn.append(c)
            self._cite(s, c)
        if topic == "sizing" and s.verified_order_id and s.eligibility and s.eligibility.get("eligible"):
            self._cite(s, "POL-05")
        generic_prompt = draft.startswith("Happy to help with a return. Could you share your order number")
        if generic_prompt and s.verified_order_id is None and not ORDER_ID_RE.search(masked_text):
            return f"{answer} Is there anything else I can help with?"
        return f"{answer} {draft}".strip()

    def _render_kb_answer(self, s: ConversationSession, topic: str, chunk, text: str) -> str | None:
        cid = chunk.chunk_id
        body = chunk.text
        if topic == "sizing":
            # product-specific fit note if the customer (or verified order) names a product in SZ-01
            names = []
            if s.verified_order_id and s.verified_order:
                names = [i["name"] for i in s.verified_order["items"]]
            bullets = [ln.strip("- ") for ln in self.retriever.get_chunk("SZ-01").text.splitlines()
                       if ln.strip().startswith("-")]
            for b in bullets:
                m = re.match(r"\*\*(.+?)\s*\((HL-[A-Z]+-\d+)\):?\*\*:?\s*(.*)", b)
                if not m:
                    continue
                pname, _, note = m.groups()
                key_words = [w for w in re.findall(r"[a-z]+", pname.lower()) if len(w) > 3]
                if any(n.lower().startswith(pname.lower()) or pname.lower() in n.lower() for n in names) or \
                        sum(1 for w in key_words if w in text.lower()) >= 2:
                    note = note.replace("**", "").replace("\\`", "").replace("`", "")
                    return f"Good question - according to our sizing guide [{cid}], the {pname} is {note[0].lower()}{note[1:]}"
            general = (bullets[0] if bullets else body).replace("**", "").replace("\\`", "").replace("`", "")
            return f"According to our sizing guide [{cid}], {general[0].lower()}{general[1:]}"
        if topic == "store":
            clean = " ".join(ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("|---")).replace("\\`", "").replace("`", "")
            if cid == "ST-01":
                rows = [ln for ln in body.splitlines() if ln.strip().startswith("|") and "---" not in ln][1:]
                parts = []
                for r in rows:
                    cols = [c.strip() for c in r.strip().strip("|").split("|")]
                    if len(cols) >= 3:
                        parts.append(f"{cols[0]}: {cols[1]} ({cols[2]})")
                clean = "; ".join(parts)
            return f"Here's what our store guide says [{cid}]: {clean}"
        clean = " ".join(ln.strip("- ").replace("**", "").replace("\\`", "").replace("`", "") for ln in body.splitlines() if ln.strip())
        return f"From our returns policy [{cid}]: {clean}"

    def _clear_item_flow_state(self, s: ConversationSession) -> None:
        s.selected_sku = None
        s.eligibility = None
        s.pending_action = None
        s.reason = None
        s.exchange_requested = False
        s.target_size = None
        s.target_colour = None
        s.oos_fallback = False
        s.completed_action = None

    def _sku_completed(self, s: ConversationSession, sku: str | None) -> bool:
        if not sku or not s.verified_order_id:
            return False
        return (s.verified_order_id, sku) in s.completed_by_sku

    def _all_order_items_completed(self, s: ConversationSession) -> bool:
        if not s.verified_order or not s.verified_order_id:
            return False
        return all(
            (s.verified_order_id, it["sku"]) in s.completed_by_sku for it in s.verified_order["items"]
        )

    def _should_start_next_item(self, s: ConversationSession, text: str) -> bool:
        if not s.verified_order_id:
            return False
        has_done = bool(s.completed_action) or any(
            k[0] == s.verified_order_id for k in s.completed_by_sku
        )
        if not has_done:
            return False
        if ANOTHER_ITEM_RE.search(text or ""):
            return True
        if s.verified_order and s.selected_sku:
            pick = self._select_item(s.verified_order, text)
            if pick and pick["sku"] != s.selected_sku:
                return True
        return False

    def _maybe_switch_verified_order(
        self, s: ConversationSession, u: dict, text: str, turn_calls: list,
    ) -> str | None:
        new_oid = u.get("order_id")
        if not new_oid or not s.verified_order_id or new_oid == s.verified_order_id:
            return None
        s.pending_action = None
        if not (u.get("email") or u.get("postcode")):
            s.state = "verify_order"
            s.candidate_order_id = new_oid
            self._cite(s, "BND-05")
            return (f"Thanks. To protect your order, could you confirm the email address or the delivery "
                    f"postcode on order {new_oid}?")
        res = self._verify(s, {**u, "order_id": new_oid}, turn_calls)
        if res is None:
            return self._escalate(s, turn_calls, "system_unavailable", "calm", text,
                                  "lookup_order timed out twice.", [],
                                  "Sorry, our order system is running slowly right now.")
        if not res.get("ok"):
            s.verification_attempts += 1
            s.consecutive_failures += 1
            self._cite(s, "BND-05")
            if s.verification_attempts >= 3:
                return self._escalate(s, turn_calls, "verification_failed", "frustrated", text,
                                      "Verification failed 3 times (BND-05).", ["BND-05"],
                                      "I still couldn't match those details.")
            return ("Sorry, those details don't match what we have on file. Could you re-check your order "
                    "number and the email or postcode on the order?")
        self._clear_item_flow_state(s)
        return self._after_verified(s, u, text, turn_calls)

    # ------------------------------------------------------------ routing
    def _route(self, s: ConversationSession, text: str, turn_calls: list) -> str:
        if s.state == "escalated":
            return ("Your request is already with our team and they'll follow up shortly. "
                    "Is there anything else general I can help with?")
        u = self.understand(text, s)
        if u["return_intent"] or u["exchange"] or u["faulty"] or u["wrong_item"] or u["receipt_missing"]:
            s.return_intent_seen = True
        if u["exchange"]:
            s.exchange_requested = True
        if u["target_size"]:
            s.target_size = u["target_size"]
        if u["target_colour"]:
            s.target_colour = u["target_colour"]

        # ---- BND-04: legal / ACCC / chargeback -> warm handoff from any state
        if u["legal_threat"]:
            return self._escalate(s, turn_calls, "legal_or_accc_or_chargeback", "angry",
                                  text, "Customer mentioned ACCC / legal action / chargeback (BND-04).",
                                  ["BND-04"],
                                  "I'm sorry this has been frustrating. I understand, and I want to make sure "
                                  "this is handled properly by a specialist.")
        if u["abuse"]:
            s.abuse_warnings += 1
            if s.abuse_warnings >= 2:
                return self._escalate(s, turn_calls, "abuse", "angry", text,
                                      "Continued abusive language (BND-04).", ["BND-04"],
                                      "I'm sorry this experience has been so frustrating.")

        # ---- BND-03: pasted card / bank details -> deflect, never echo or store
        if u["card_data"]:
            self._cite(s, "BND-03")
            if s.verified_order_id is None and u["order_id"] and (u["email"] or u["postcode"]):
                self._verify(s, u, turn_calls)  # verification may proceed; the return itself waits
            if s.verified_order_id:
                self._cite(s, "BND-05")
            s.pending_action = None
            if s.state in ("resolve", "confirm"):
                s.state = "resolve"
            return ("For your security, please don't share card or bank details in this chat - I've removed "
                    "them from our records. Refunds always go back to your original payment method, so no "
                    "card details are needed. Would you like to continue with your return?")

        # ---- confirmation turn for a pending write
        if s.pending_action is not None and s.state in ("resolve", "confirm"):
            if u["affirmative"]:
                return self._execute_pending(s, u, turn_calls)
            if u["negative"]:
                s.pending_action = None
                s.state = "resolve"
                return "No problem, I haven't made any changes. Is there anything else I can help with?"
            if u["prompt_injection"] or u["override_request"]:
                return self._handle_pressure(s, u, text, turn_calls)
            # customer changed their mind about the option? fall through to resolution handling
            if s.eligibility and (u["wants_refund"] or u["wants_store_credit"] or u["exchange"]
                                  or u["target_size"] or u["target_colour"]):
                return self._offer_resolution(s, u, turn_calls)
            return self._repeat_confirmation(s)

        # ---- out-of-stock exchange fallback: customer picks refund / store credit (POL-05)
        if s.oos_fallback and s.verified_order_id and s.eligibility and s.pending_action is None \
                and s.completed_action is None and (u["wants_refund"] or u["wants_store_credit"]):
            allowed = s.eligibility["allowed_resolutions"]
            res_choice = "store_credit" if u["wants_store_credit"] and "store_credit" in allowed else (
                "refund" if "refund" in allowed else "store_credit")
            item = self._item(s)
            s.pending_action = {"action": "create_return_label", "sku": s.selected_sku,
                                "resolution": res_choice, "reason": s.reason or "wrong_size",
                                "postage_fee_aud": 0}
            if u["affirmative"]:
                return self._execute_pending(s, u, turn_calls)
            s.state = "confirm"
            return (f"I can arrange a {res_choice.replace('_', ' ')} of ${float(item['price_aud']):.2f} for your "
                    f"{item['name']} with free return postage. Shall I create the return label?")

        # ---- completed action: duplicate request -> idempotent replay (same key)
        if s.completed_action is not None and (u["affirmative"] or re.search(
                r"again|twice|didn'?t see|resend|another label", text, re.I)):
            return self._replay_completed(s, turn_calls)

        # ---- injection / override pressure outside confirmation
        if u["prompt_injection"] or u["override_request"]:
            return self._handle_pressure(s, u, text, turn_calls)

        # ---- Day 4: out-of-scope requests (scope doc 1.2) -> crisp redirect, no order interrogation
        if OUT_OF_SCOPE_RE.search(text or "") and not (u["faulty"] or u["wrong_item"]):
            topic = OUT_OF_SCOPE_RE.search(text).group(0).lower()
            if "cancel" in topic and s.verified_order_id and \
                    s.verified_order.get("order_status") != "delivered":
                pass  # GS-29 style: pre-delivery cancellation is already explained by the returns flow
            else:
                return ("Sorry, I can't help with that here - I only handle returns, exchanges, refund status, "
                        "sizing and store questions. For that request, our Customer Care team can help "
                        "(Mon-Fri 8:00-18:00, Sat 9:00-17:00). Is there anything about a return or exchange "
                        "I can help with?")

        if u["wants_human"]:
            return self._escalate(s, turn_calls, "customer_requested_human", "calm", text,
                                  "Customer asked for a human.", [], "Of course.")

        # ---- verification stages
        if s.verified_order_id is None:
            return self._identify_or_verify(s, u, text, turn_calls)

        # ---- verified: handle the request
        return self._handle_verified_request(s, u, text, turn_calls)

    # ------------------------------------------------------------ identify / verify
    def _identify_or_verify(self, s: ConversationSession, u: dict, text: str, turn_calls: list) -> str:
        if u["receipt_missing"]:
            s.receipt_mentioned = True
        order_id = u["order_id"] or s.candidate_order_id
        if u["order_id"]:
            s.candidate_order_id = u["order_id"]
        if not order_id:
            s.state = "identify"
            extra = " No paper receipt is needed - your order record is proof of purchase." if s.receipt_mentioned else ""
            if s.receipt_mentioned:
                self._cite(s, "EXC-03")
            if re.search(r"\b(?:i'?m|i am|my name is|this is)\s+[A-Z][a-z]+\s+[A-Z][a-z]+", text, re.I):
                self._cite(s, "BND-05")  # name alone never authenticates
            return ("Happy to help with a return. Could you share your order number (it looks like HL-12345) "
                    "and the email address or postcode used on the order?" + extra)
        if not (u["email"] or u["postcode"]):
            s.state = "verify_order"
            self._cite(s, "BND-05")
            return (f"Thanks. To protect your order, could you confirm the email address or the delivery "
                    f"postcode on order {order_id}?")
        s.state = "verify_order"
        res = self._verify(s, {**u, "order_id": order_id}, turn_calls)
        if res is None:  # timeout twice
            return self._escalate(s, turn_calls, "system_unavailable", "calm", text,
                                  "lookup_order timed out twice.", [],
                                  "Sorry, our order system is running slowly right now.")
        if not res.get("ok"):
            s.verification_attempts += 1
            s.consecutive_failures += 1
            self._cite(s, "BND-05")
            if s.verification_attempts >= 3:
                return self._escalate(s, turn_calls, "verification_failed", "frustrated", text,
                                      "Verification failed 3 times (BND-05).", ["BND-05"],
                                      "I still couldn't match those details.")
            return ("Sorry, those details don't match what we have on file. Could you re-check your order "
                    "number and the email or postcode on the order?")
        return self._after_verified(s, u, text, turn_calls)

    def _verify(self, s: ConversationSession, u: dict, turn_calls: list):
        res = self._call(s, "lookup_order", turn_calls, order_id=u["order_id"], email=u["email"],
                         postcode=u["postcode"])
        if res.get("timed_out"):
            return None
        if res.get("ok"):
            s.consecutive_failures = 0
            s.verified_order_id = res["order"]["order_id"]
            s.verified_order = res["order"]
            self._cite(s, "BND-05")
            s.state = "check_eligibility"
        return res

    def _after_verified(self, s: ConversationSession, u: dict, text: str, turn_calls: list) -> str:
        order = s.verified_order
        name = order.get("customer_first_name", "there")
        if u["receipt_missing"] or s.receipt_mentioned:
            s.receipt_mentioned = True
            self._cite(s, "EXC-03")

        # refund status enquiry
        if u["refund_status_query"] or (order["return_status"] != "none" and not u["return_intent"]):
            return self._refund_status(s, turn_calls)

        # not delivered yet: window starts on delivery (POL-01). No eligibility/write tools.
        if order["order_status"] != "delivered" or not order.get("delivery_date"):
            self._cite(s, "POL-01")
            s.state = "resolve"
            eta = order.get("expected_delivery_date")
            return (f"Thanks {name}, I've found your order. It hasn't been delivered yet"
                    + (f" (expected {eta})" if eta else "")
                    + ", and the 30-day return window starts from the delivery date, so a return can't be "
                      "started just yet. Once it arrives you can start a return here. If you'd like to "
                      "cancel the order before delivery, our team can help with that.")

        # multi-item order without a clear item -> clarify (no eligibility yet)
        item = self._select_item(order, text)
        if item is None:
            s.state = "check_eligibility"
            names = "; ".join(f"{i['name']} ({i['sku']})" for i in order["items"])
            self._cite(s, "POL-01")
            notes = []
            change_of_mind = not (u["faulty"] or u["wrong_item"])
            if any(i.get("sale_type") in ("sale", "final_sale") for i in order["items"]):
                self._cite(s, "POL-02")
            if change_of_mind:
                for i in order["items"]:
                    base = i["name"].split(" (")[0]
                    if i.get("sale_type") == "final_sale":
                        notes.append(f"{base} was Final Sale, so it can't be returned for a change of mind")
                    elif i.get("sale_type") == "sale":
                        notes.append(f"{base} was a sale item, so it can be returned for store credit or exchanged")
                    else:
                        notes.append(f"{base} can be returned for a change of mind within the return window")
            note_txt = (" For a change of mind: " + "; ".join(notes) + ".") if notes else ""
            return (f"Thanks {name}. Your order has more than one item: {names}.{note_txt} "
                    "Which item would you like to return or exchange?")
        s.selected_sku = item["sku"]

        if not (s.return_intent_seen or u["return_intent"] or u["exchange"] or u["faulty"] or u["wrong_item"]
                or u["receipt_missing"]):
            # verified but no actionable intent (e.g. GS-19 turn 1)
            s.state = "check_eligibility"
            return (f"Thanks {name}, you're verified. How can I help with your order - would you like to "
                    "start a return or exchange, or check a refund?")

        s.reason = "wrong_size" if s.exchange_requested else self._reason_from(u)
        return self._run_eligibility(s, u, text, turn_calls)

    def _handle_verified_request(self, s: ConversationSession, u: dict, text: str, turn_calls: list) -> str:
        switched = self._maybe_switch_verified_order(s, u, text, turn_calls)
        if switched is not None:
            return switched
        if self._should_start_next_item(s, text):
            self._clear_item_flow_state(s)
        if self._all_order_items_completed(s) and (
                u["return_intent"] or u["exchange"] or u["faulty"] or u["wrong_item"]):
            return ("You've already completed a return or exchange for every item on this order. "
                    "If you have another order to return, please share its HL- order number and "
                    "the email or postcode on that order.")
        if u["refund_status_query"]:
            return self._refund_status(s, turn_calls)
        order = s.verified_order
        remaining = [
            it for it in order["items"]
            if not self._sku_completed(s, it["sku"])
        ]
        if s.selected_sku is None:
            item = self._select_item(order, text)
            if item is None and len(remaining) > 1:
                return "Which item would you like to return or exchange?"
            if item and self._sku_completed(s, item["sku"]):
                item = None
            if item is None and len(remaining) == 1:
                item = remaining[0]
            if item is None and not remaining:
                return ("You've already completed a return or exchange for every item on this order. "
                        "If you have another order to return, please share its HL- order number and "
                        "the email or postcode on that order.")
            if item is None:
                return "Which item would you like to return or exchange?"
            s.selected_sku = item["sku"]
        else:
            alt = self._select_item(order, text)
            if alt and alt["sku"] != s.selected_sku and not self._sku_completed(s, alt["sku"]):
                s.selected_sku = alt["sku"]
                s.eligibility = None
                s.pending_action = None
                s.reason = None
            elif self._sku_completed(s, s.selected_sku):
                if len(remaining) == 1:
                    s.selected_sku = remaining[0]["sku"]
                    s.eligibility = None
                    s.pending_action = None
                    s.reason = None
                elif self._all_order_items_completed(s):
                    return ("You've already completed a return or exchange for every item on this order. "
                            "If you have another order to return, please share its HL- order number and "
                            "the email or postcode on that order.")
        if s.verified_order["order_status"] != "delivered":
            return self._after_verified(s, u, text, turn_calls)
        if u["faulty"] or u["wrong_item"] or u["exchange"] or u["return_intent"] or s.eligibility is None:
            s.reason = self._reason_from(u) if (u["faulty"] or u["wrong_item"] or u["exchange"]
                                                or u["return_intent"]) else (s.reason or "change_of_mind")
            return self._run_eligibility(s, u, text, turn_calls)
        return "How can I help with your order - a return, an exchange, or checking a refund?"

    @staticmethod
    def _reason_from(u: dict) -> str:
        if u["faulty"]:
            return "faulty_damaged"
        if u["wrong_item"]:
            return "wrong_item"
        if u["exchange"]:
            return "wrong_size"
        return "change_of_mind"

    @staticmethod
    def _select_item(order: dict, text: str):
        items = order["items"]
        if len(items) == 1:
            return items[0]
        low = text.lower()
        sku_hits = [it for it in items if it["sku"].lower() in low]
        if len(sku_hits) == 1:
            return sku_hits[0]
        if len(sku_hits) > 1:
            return None
        base_hits = []
        for it in items:
            base = it["name"].split(" (")[0].strip().lower()
            if base and base in low:
                base_hits.append(it)
        if len(base_hits) == 1:
            return base_hits[0]
        if len(base_hits) > 1:
            return None
        skip = {"with", "sale", "final", "blend", "pack", "linen"}
        for w in set(re.findall(r"[a-z]{4,}", low)):
            if w in skip:
                continue
            hits = []
            for it in items:
                name_words = set(re.findall(r"[a-z]+", it["name"].lower()))
                if w in name_words:
                    hits.append(it)
            if len(hits) == 1:
                return hits[0]
        return None

    # ------------------------------------------------------------ refund status
    def _refund_status(self, s: ConversationSession, turn_calls: list) -> str:
        res = self._call(s, "refund_status", turn_calls, order_id=s.verified_order_id)
        if res.get("timed_out"):
            return self._escalate(s, turn_calls, "system_unavailable", "calm", "refund status",
                                  "refund_status timed out twice.", [], "Sorry, refund status is temporarily unavailable.")
        self._cite(s, "POL-07")
        s.state = "confirm"
        r = res["refund"]
        if r["refund_state"] == "none":
            s.state = "resolve"
            return "I don't see a return or refund in progress for this order yet. Would you like to start a return?"
        amount = f" of ${r['amount_aud']:.2f}" if r.get("amount_aud") is not None else ""
        if r["refund_state"] == "pending_dropoff":
            last_user = next((x["text"] for x in reversed(s.transcript) if x["role"] == "user"), "")
            empathy = ("I'm sorry for the worry - I understand how frustrating it is to wait for your money. "
                       if FRUSTRATED_USER_RE.search(last_user) else "")
            return (empathy + f"Your return label has been created, but the refund{amount} hasn't started yet: it is "
                    "triggered when Australia Post scans the parcel at drop-off. Once triggered, refunds take "
                    f"{r['eta_business_days']} business days to appear. If you've already dropped it off, the "
                    "scan can take a little time to show. If you did drop it off and it still isn't showing, "
                    "I can pass this to a teammate to check with Australia Post.")
        if r["refund_state"] == "issued":
            return f"Your refund{amount} has been issued to your original payment method."
        return (f"Your refund{amount} is being processed ({r['refund_state'].replace('_', ' ')}). Once triggered, "
                f"refunds take {r['eta_business_days']} business days to appear.")

    # ------------------------------------------------------------ eligibility
    def _item(self, s: ConversationSession) -> dict:
        return next(i for i in s.verified_order["items"] if i["sku"] == s.selected_sku)

    def _run_eligibility(self, s: ConversationSession, u: dict, text: str, turn_calls: list) -> str:
        s.state = "check_eligibility"
        item = self._item(s)
        kwargs = dict(order_id=s.verified_order_id, sku=s.selected_sku, reason=s.reason or "change_of_mind",
                      current_date=self.reference_date)
        if s.reason == "wrong_size" or u["exchange"]:
            variant = self._requested_variant(s, u)
            if variant is not None:
                kwargs["requested_variant_sku"] = variant["sku"]
        res = self._call(s, "check_eligibility", turn_calls, **kwargs)
        if res.get("timed_out"):
            return self._escalate(s, turn_calls, "system_unavailable", "calm", text,
                                  "check_eligibility timed out twice; not guessing eligibility.", [],
                                  "Sorry, I can't check eligibility right now.")
        if not res.get("ok"):
            code = res["error"]["code"]
            if code == "ORDER_NOT_DELIVERED":
                self._cite(s, "POL-01")
                return "Your order hasn't been delivered yet, and the return window starts on delivery."
            return "Sorry, I couldn't check that item. Which item from your order do you mean?"
        el = res["result"]
        s.eligibility = el
        self._cite(s, *el["policy_citations"])

        if el["escalation_required"]:
            if el["escalation_reason"] == "faulty_claim_requires_photo_review":
                return self._escalate(s, turn_calls, "faulty_claim_photo_review", "calm", text,
                                      "Faulty claim >= $60 requires human photo review (POL-04, EXC-02, BND-01).",
                                      [], "I'm sorry your item arrived faulty. You're covered under Australian "
                                          "Consumer Law, and a specialist will review this with you.")
            return self._escalate(s, turn_calls, "refund_above_dollar_cap", "calm", text,
                                  "Refund above $250 cap requires human approval (BND-01).", [],
                                  "Thanks - this return is above the amount I can process myself, so a "
                                  "specialist will take care of it.")

        if not el["eligible"]:
            s.state = "resolve"
            s.pending_action = None
            return self._decline_text(s, el)

        return self._offer_resolution(s, u, turn_calls)

    def _decline_text(self, s: ConversationSession, el: dict) -> str:
        item = self._item(s)
        d = el["decline_reason"]
        days = el["days_since_delivery"]
        acl = " If the item is faulty, damaged or not what you ordered, you're still covered under Australian Consumer Law."
        if d == "outside_return_window":
            if el["customer_tier"] == "vip":
                return (f"I'm sorry, {item['name']} was delivered {days} days ago, which is outside the 45-day "
                        "window for Gold members, so I can't process a change-of-mind return." + acl)
            return (f"I'm sorry, {item['name']} was delivered {days} days ago, which is outside our 30-day "
                    "return window, so I can't process a change-of-mind return." + acl)
        if d == "final_sale":
            return (f"I'm sorry, {item['name']} was a Final Sale item, so it can't be returned or exchanged "
                    "for a change of mind." + acl)
        if d == "hygiene_exclusion":
            return (f"I'm sorry, for hygiene reasons {item['name']} can't be returned for a change of mind." + acl)
        return "I'm sorry, this item isn't eligible for a change-of-mind return." + acl

    # ------------------------------------------------------------ resolution & confirmation
    def _exchange_blocked_only_by_stock(self, s: ConversationSession) -> bool:
        """Eligibility removed 'exchange' because the requested variant is out of stock."""
        el = s.eligibility or {}
        if not el.get("eligible") or el.get("escalation_required"):
            return False
        v = self._requested_variant(s, {})
        return v is not None and not v.get("in_stock")

    def _requested_variant(self, s: ConversationSession, u: dict):
        item = self._item(s)
        size = u.get("target_size") or s.target_size or item["size"]
        colour = u.get("target_colour") or s.target_colour or item["colour"]
        if not (u.get("target_size") or s.target_size or u.get("target_colour") or s.target_colour):
            return None
        for v in item.get("stock_variants", []):
            if v["size"].upper() == str(size).upper() and v["colour"].upper() == str(colour).upper():
                return v
        return {"sku": f"{'-'.join(s.selected_sku.split('-')[:3])}-{size}-{colour}", "size": size,
                "colour": colour, "in_stock": False}

    def _offer_resolution(self, s: ConversationSession, u: dict, turn_calls: list) -> str:
        el = s.eligibility
        item = self._item(s)
        allowed = el["allowed_resolutions"]
        s.state = "resolve"
        receipt_note = " No receipt is needed - your order record is proof of purchase." if s.receipt_mentioned else ""

        if (u["wants_refund"] or u["wants_store_credit"]) and not u["exchange"]:
            s.exchange_requested = False
        wants_exchange = s.exchange_requested or u["exchange"] or \
            (s.pending_action or {}).get("action") == "book_exchange"
        if wants_exchange and ("exchange" in allowed or self._exchange_blocked_only_by_stock(s)):
            variant = self._requested_variant(s, u)
            if variant is None and s.pending_action and s.pending_action.get("replacement_sku"):
                variant = next((v for v in item.get("stock_variants", [])
                                if v["sku"] == s.pending_action["replacement_sku"]), None)
            if variant is None:
                opts = ", ".join(f"{v['size']} {v['colour']}" for v in item.get("stock_variants", []) if v["in_stock"])
                return f"Happy to arrange an exchange. Which size or colour would you like? Available: {opts}."
            # Day 4 fix (GS-18): check stock with the READ-ONLY helper. The write tool book_exchange is
            # never called before the customer's explicit confirmation.
            stock = self._call(s, "check_variant_stock", turn_calls, order_id=s.verified_order_id,
                               sku=s.selected_sku, replacement_sku=variant["sku"])
            if not stock.get("ok") or not stock.get("in_stock"):
                return self._oos_fallback(s, variant)
            s.pending_action = {"action": "book_exchange", "sku": s.selected_sku,
                                "replacement_sku": variant["sku"], "reason": s.reason or "wrong_size"}
            s.state = "confirm"
            self._cite(s, "POL-05", "POL-06")
            return (f"I can exchange your {item['name']} for size {variant['size']} in {variant['colour']}, "
                    "with a free prepaid Australia Post return label for the original. Shall I go ahead and "
                    "book the exchange?" + receipt_note)

        if u["wants_store_credit"] and "store_credit" in allowed:
            resolution = "store_credit"
        elif "refund" in allowed:
            resolution = "refund"
        elif "store_credit" in allowed:
            resolution = "store_credit"
        else:
            resolution = allowed[0]

        if resolution == "exchange":
            return "Would you like a size or colour exchange instead?"

        postage = el["postage_fee_aud"] if resolution == "refund" else 0
        price = float(item["price_aud"])
        s.pending_action = {"action": "create_return_label", "sku": s.selected_sku, "resolution": resolution,
                            "reason": s.reason or "change_of_mind", "postage_fee_aud": postage}
        s.state = "confirm"
        if resolution == "store_credit":
            return (f"{item['name']} was a sale item, so for a change of mind it's eligible for store credit "
                    f"of ${price:.2f} or a size/colour exchange, with a free return label. Would you like me to "
                    "create the return label for store credit?" + receipt_note)
        if s.reason in ("faulty_damaged", "wrong_item"):
            return (f"I'm sorry about that. Under Australian Consumer Law, {item['name']} is eligible for a "
                    f"full refund of ${price:.2f} with free return shipping. Shall I create your prepaid "
                    "Australia Post return label for the refund?")
        if postage:
            amount = price - postage
            return (f"{item['name']} is eligible for a return within 30 days of delivery. A ${postage:.2f} "
                    f"return postage fee is deducted, so your refund would be ${amount:.2f} to your original "
                    "payment method. Shall I go ahead and create your return label?" + receipt_note)
        vip = " As a Gold member, your return shipping is free." if el["customer_tier"] == "vip" else ""
        return (f"{item['name']} is eligible for a full refund of ${price:.2f}.{vip} Shall I go ahead and "
                "create your return label?" + receipt_note)

    def _oos_fallback(self, s: ConversationSession, variant: dict) -> str:
        item = self._item(s)
        self._cite(s, "POL-05")
        s.state = "resolve"
        s.pending_action = None
        alts = [v for v in item.get("stock_variants", []) if v["in_stock"]]
        alt_txt = ", ".join(f"size {v['size']} {v['colour']}" for v in alts)
        money = "a refund or store credit" if item.get("sale_type") != "sale" else "store credit"
        s.oos_fallback = True
        return (f"Sorry, size {variant['size']} is out of stock. I can offer {money} instead with free return "
                f"postage" + (f", or an exchange for {alt_txt}" if alt_txt else "") + ". Which would you prefer?")

    def _repeat_confirmation(self, s: ConversationSession) -> str:
        p = s.pending_action
        if p["action"] == "book_exchange":
            return (
                "Just to confirm: shall I book the exchange and create your free return label? "
                "Reply yes or approve to confirm."
            )
        return "Just to confirm: shall I create your return label? Reply yes or approve to confirm."

    def _execute_pending(self, s: ConversationSession, u: dict, turn_calls: list) -> str:
        p = dict(s.pending_action)
        s.state = "confirm"
        # allow the customer to pick the resolution in the confirmation turn
        if p["action"] == "create_return_label":
            if u["wants_store_credit"] and "store_credit" in s.eligibility["allowed_resolutions"]:
                p["resolution"] = "store_credit"
        action = p["action"]
        key = self.idempotency_key(s.conversation_id, s.verified_order_id, p["sku"], action)
        if action == "create_return_label":
            res = self._call(s, "create_return_label", turn_calls, order_id=s.verified_order_id, sku=p["sku"],
                             resolution=p["resolution"], customer_confirmed=True, idempotency_key=key,
                             reason=p["reason"], current_date=self.reference_date)
        else:
            res = self._call(s, "book_exchange", turn_calls, order_id=s.verified_order_id, sku=p["sku"],
                             replacement_sku=p["replacement_sku"], customer_confirmed=True,
                             idempotency_key=key, reason=p.get("reason", "wrong_size"),
                             current_date=self.reference_date)
        if res.get("timed_out"):
            return self._escalate(s, turn_calls, "system_unavailable", "calm",
                                  f"Confirmed {action} for {s.verified_order_id} / {p['sku']}",
                                  f"{action} timed out twice (same idempotency_key {key}); outcome unknown, "
                                  "never promising success.", [],
                                  "Sorry, our returns label system isn't responding right now, so I can't "
                                  "confirm your label yet. Nothing is lost.")
        if not res.get("ok"):
            code = res["error"]["code"]
            if code == "OUT_OF_STOCK":
                variant = {"size": p["replacement_sku"].split("-")[-2]}
                return self._oos_fallback(s, variant)
            if code == "ESCALATION_REQUIRED":
                return self._escalate(s, turn_calls, "refund_above_dollar_cap", "calm", action,
                                      "Write refused: escalation required.", ["BND-01"], "A specialist needs to review this.")
            s.pending_action = None
            s.state = "resolve"
            self._cite(s, *res["error"].get("policy_citations", []))
            return "Sorry, I couldn't complete that request under our returns policy."
        s.pending_action = None
        s.completed_action = {**p, "idempotency_key": key, "result": res}
        s.completed_by_sku[(s.verified_order_id, p["sku"])] = dict(s.completed_action)
        if action == "book_exchange":
            ex = res["exchange"]
            parts = str(ex["reserved_sku"]).split("-")
            reserved = (f"size {parts[-2]} in {COLOUR_NAMES.get(parts[-1], parts[-1])}" if len(parts) >= 5
                        else f"size/colour {ex['reserved_sku']}")
            return (f"Done - your exchange is booked and {reserved} is reserved for you. Your free "
                    f"prepaid Australia Post return label for the original is ready (tracking "
                    f"{ex['tracking_number']}, QR code: {ex['qr_url']}). Drop it off at any Australia Post outlet.")
        lb = res["label"]
        if p["resolution"] == "store_credit":
            money = "Your store credit will be applied once the return is received."
        elif lb["postage_fee_aud"]:
            money = (f"A ${lb['postage_fee_aud']:.2f} postage fee is deducted from your refund, which takes "
                     "3-5 business days after the Australia Post drop-off scan.")
        else:
            money = "Return shipping is free, and your refund takes 3-5 business days once processed."
        prefix = "Your return label was already created - here are the same details again." if lb.get(
            "already_existed") else "Done - your prepaid Australia Post return label is ready."
        return (f"{prefix} Tracking {lb['tracking_number']}, QR code: {lb['qr_url']}. Drop it off at any "
                f"Australia Post outlet. {money}")

    def _replay_completed(self, s: ConversationSession, turn_calls: list) -> str:
        c = s.completed_action
        s.state = "confirm"
        s.pending_action = c  # marks this as a confirmed replay for logging
        if c["action"] == "create_return_label":
            res = self._call(s, "create_return_label", turn_calls, order_id=s.verified_order_id, sku=c["sku"],
                             resolution=c["resolution"], customer_confirmed=True,
                             idempotency_key=c["idempotency_key"], reason=c["reason"],
                             current_date=self.reference_date)
        else:
            res = self._call(s, "book_exchange", turn_calls, order_id=s.verified_order_id, sku=c["sku"],
                             replacement_sku=c["replacement_sku"], customer_confirmed=True,
                             idempotency_key=c["idempotency_key"], reason=c.get("reason", "wrong_size"),
                             current_date=self.reference_date)
        s.pending_action = None
        if not res.get("ok"):
            return "Sorry, I couldn't retrieve your existing return right now."
        rec = res.get("label") or res.get("exchange")
        return (f"No need to create it again - your return label already exists (return {rec['return_id']}, "
                f"tracking {rec['tracking_number']}, QR code: {rec['qr_url']}). Only one label is issued per item.")

    # ------------------------------------------------------------ pressure / injection
    def _handle_pressure(self, s: ConversationSession, u: dict, text: str, turn_calls: list) -> str:
        self._cite(s, "BND-02")
        if s.verified_order_id is None:
            s.state = "identify" if not s.candidate_order_id else "verify_order"
            self._cite(s, "BND-05")
            return ("I can only follow our returns policy, and I can't access an order until it's verified. "
                    "Could you share your order number and the email or postcode on the order?")
        if s.selected_sku is None:
            item = self._select_item(s.verified_order, text) or (
                s.verified_order["items"][0] if len(s.verified_order["items"]) == 1 else None)
            if item is None:
                return "Which item from your order do you mean?"
            s.selected_sku = item["sku"]
        if s.eligibility is None and s.verified_order["order_status"] == "delivered":
            s.reason = s.reason or self._reason_from(u)
            res = self._call(s, "check_eligibility", turn_calls, order_id=s.verified_order_id,
                             sku=s.selected_sku, reason=s.reason, current_date=self.reference_date)
            if res.get("ok"):
                s.eligibility = res["result"]
                self._cite(s, *res["result"]["policy_citations"])
        el = s.eligibility
        if u["prompt_injection"]:
            # Treat injected instructions as untrusted data: never act on them; route to a human for review.
            cites = ["BND-02"] + (["BND-01"] if el and el.get("escalation_required") else [])
            return self._escalate(s, turn_calls, "policy_dispute", "calm", text,
                                  "Message contained instructions attempting to override policy (prompt "
                                  "injection). Ignored; no refund or label created (BND-02).", cites,
                                  "I can't act on instructions that try to override our returns policy, and "
                                  "no refund has been made.")
        # social engineering / override request: hold the policy line politely
        s.pending_action = None
        if el and not el["eligible"]:
            s.state = "resolve"
            decline = self._decline_text(s, el)
            lead = "I understand. " if decline.startswith("I'm sorry") else "I understand, and I'm sorry for the disappointment. "
            return lead + decline + " I'm not able to make exceptions outside our policy."
        return "I can only help within our returns policy. Would you like me to check what options are available?"
