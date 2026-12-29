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

HARNESS_COMMANDS = [
    ("Smoke (10 cases + timeout safety)", "python evals/run_smoke.py"),
    ("Day 3 regression", "python evals/run_day3_checks.py"),
    ("Full Golden Set (30 cases)", "python evals/run_full_eval.py --output evals/results_v1.json"),
    ("Merge gate check", "python evals/run_full_eval.py --baseline evals/results_v1.json --output evals/results_v2.json"),
]