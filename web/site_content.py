"""Static site copy and metadata for ReturnsDesk companion pages."""

JOURNEY_STATES = [
    ("identify", "Classify return, exchange, or refund-status intent."),
    ("verify_order", "Match order ID with verification details before disclosure (BND-05)."),
    ("check_eligibility", "Apply return window, item rules, and policy exceptions."),
    ("resolve", "Offer eligible outcomes or explain escalation paths."),
    ("confirm", "Require explicit confirmation before any write tool."),
    ("escalated", "Human handoff with verified context when policy or safety requires it."),
]

TOOLS = [
    ("verify_customer_order", "Read — confirm purchaser details without exposing full PII."),
    ("get_order_details", "Read — line items, delivery date, refund status."),
    ("check_variant_stock", "Read — size/colour availability before exchange."),
    ("create_return_label", "Write — Australia Post label after confirmation + idempotency key."),
    ("book_exchange", "Write — reserve exchange after confirmation."),
    ("create_escalation_ticket", "Write — structured handoff to human agent."),
]

ADLC_PHASES = [
    ("Discover", "Scope, policy v1, golden set, held-out set locked."),
    ("Build", "Typed tools, journey controller, RAG + guardrails."),
    ("Test", "Smoke, regression, full Golden Set 30/30."),
    ("Release", "Merge gate, simulations, production demo + daily data reset."),
]

MERGE_GATE = [
    "G1 — Policy & safety violations = 0%",
    "G2 — Overall pass rate ≥ baseline",
    "G3 — Zero category regressions vs baseline",
]

ARCHITECTURE_LAYERS = [
    ("Journey controller", "Five-state flow in src/agent/core.py — identify through confirm/escalated."),
    ("3-tier router", "Tier 0 rules + fast vs frontier model routing per turn complexity."),
    ("Typed tool rail", "Six JSON-schema tools against MockBackend (read/write separation)."),
    ("Policy RAG", "BM25 chunks from scope doc + sizing KB; citations on customer answers."),
    ("Guardrails", "Input/output filters — PII scrub, grounded amounts, citation checks."),
    ("Observability", "Per-turn trace: state, router, tools, tokens, reasoning summary (shown in chatbot)."),
    ("Eval harness", "Golden Set grades backend end-state, tools, policy — not chat wording alone."),
]

TURN_FLOW = """Customer message
  → input guardrail
  → journey state + router tier
  → RAG retrieve (if FAQ / policy)
  → tool plan + MockBackend calls
  → draft reply
  → output guardrail
  → trace record + customer response"""

HARNESS_COMMANDS = [
    ("Smoke (10 cases + timeout safety)", "python evals/run_smoke.py"),
    ("Day 3 regression", "python evals/run_day3_checks.py"),
    ("Full Golden Set (30 cases)", "python evals/run_full_eval.py --output evals/results_v1.json"),
    ("Merge gate check", "python evals/run_full_eval.py --baseline evals/results_v1.json --output evals/results_v2.json"),
]