"""Business-friendly site copy for Agent design pages."""

JOURNEY_STATES = [
    ("Identify", "Understand whether the customer wants a return, an exchange, or a refund update."),
    ("Verify order", "Confirm the order number plus email or postcode before sharing any order details."),
    ("Check eligibility", "Apply fixed store rules on return windows, item types, fees, and exceptions."),
    ("Resolve", "Present the options the order qualifies for, or explain why a team member needs to step in."),
    ("Confirm", "Wait for a clear customer yes before creating a return label or booking an exchange."),
    ("Escalated", "Hand over to a human specialist with full verified context when policy or safety requires it."),
]

MODEL_ROUTING = {
    "intro": (
        "An AI model holds the conversation. Each turn is sorted as routine or complex and sent to a fast or "
        "stronger model via OpenRouter first, then Gemini if the primary call fails. Fixed store rules decide "
        "eligibility and perform every write — nothing is created until the customer clearly says yes. If both "
        "AI backends are unavailable, the deterministic rule engine replies instead."
    ),
    "tiers": [
        {
            "name": "Sorting step",
            "badge": "Every message",
            "when": "Runs first on every customer turn before any reply is drafted.",
            "handles": "Checks safety, identifies intent, and decides whether the turn is routine or complex.",
        },
        {
            "name": "Routine requests",
            "badge": "Routine",
            "when": "Uses the configured fast AI model (OpenRouter or Gemini) for straightforward, high-volume support turns where one clear rule applies.",
            "handles": "Greetings, asking for order ID or email, refund status updates, standard single-item returns, and simple sizing or store-hours questions.",
        },
        {
            "name": "Complex requests",
            "badge": "Complex",
            "when": "Uses the configured stronger AI model when rules conflict, stakes are higher, or extra judgement is needed.",
            "handles": "Faulty Final Sale items under Australian Consumer Law, VIP grace-window exceptions, multi-item orders with mixed rules, out-of-stock exchange pivots, high-value refunds, and legal or abusive messages.",
        },
    ],
}

TOOLS = [
    (
        "lookup_order",
        "Read only",
        "Checks that the order exists and matches the buyer's email or postcode before anything is shown. Makes no changes.",
    ),
    (
        "check_eligibility",
        "Read only",
        "Applies the store's fixed rule book: delivery date, sale type, faulty item rules, VIP grace, and postage fees. Pure business logic — no AI guesswork.",
    ),
    (
        "check_variant_stock",
        "Read only",
        "Checks whether the requested replacement size or colour is in stock before offering an exchange.",
    ),
    (
        "refund_status",
        "Read only",
        "Looks up where a refund currently sits (waiting for parcel drop-off, warehouse check, or paid).",
    ),
    (
        "create_return_label",
        "Creates record",
        "Generates an Australia Post return label only after the customer confirms. Uses a unique key so a double-click never creates two labels.",
    ),
    (
        "book_exchange",
        "Creates record",
        "Reserves the replacement item only after customer confirmation. Blocked automatically if out of stock or ineligible.",
    ),
    (
        "escalate_to_human",
        "Creates record",
        "Opens a support ticket for a human teammate with verified order details whenever the desk hits a policy or safety limit.",
    ),
]

POLICY_ORIGINS = [
    (
        "POL",
        "Published customer policies",
        "Taken straight from the store's public returns page — the 30-day return window, sale rules, hygiene rules, faulty-item rights under Australian Consumer Law, exchanges, postage fees, and refund timing.",
    ),
    (
        "EXC",
        "Internal exceptions (“policy behind the policy”)",
        "Unwritten practices uncovered with store managers and support leads — what experienced reps actually do (like giving Gold VIPs 45 days, fast-tracking faulty claims under $60 without photos, or accepting order lookup instead of a paper receipt). Applied quietly without advertising loopholes.",
    ),
    (
        "BND",
        "Hard company boundaries",
        "Non-negotiable risk, legal, and privacy limits agreed with leadership — such as human sign-off over $250, never overriding policy on demand, never storing card numbers, escalating legal or abusive messages immediately, and verifying identity before showing order details.",
    ),
    (
        "SZ & ST",
        "Sizing & store guide",
        "Everyday fit advice and retail store details from the merchandising and store-operations teams — size charts, fabric fit notes, store opening hours, and in-store drop-off options.",
    ),
]

POLICY_CHUNKS = [
    ("POL-01", "Standard return window", "30 days from delivery for eligible full-price items."),
    ("POL-02", "Sale and clearance", "Standard sale gets store credit or exchange; Final Sale cannot be returned for change of mind."),
    ("POL-03", "Hygiene exclusions", "Swimwear (liner removed), underwear, pierced earrings, and opened cosmetics cannot be returned for change of mind."),
    ("POL-04", "Faulty or wrong item", "Australian Consumer Law applies — faulty or wrong items qualify for a free return or replacement even on Final Sale."),
    ("POL-05", "Exchanges", "One free size or colour swap when stock exists; otherwise offer refund or store credit."),
    ("POL-06", "Return labels and postage", "Free for exchanges, faulty items, and VIPs; $9.95 postage deducted on standard change-of-mind refunds."),
    ("POL-07", "Refund timing", "Triggered at AusPost scan under $200, or after warehouse check at $200+; takes 3–5 business days."),
    ("EXC-01", "VIP grace window", "Gold VIP customers receive 45 days instead of 30 and free return postage."),
    ("EXC-02", "Faulty fast track", "Faulty items under $60 are approved straight away; $60+ goes to a human for photo review."),
    ("EXC-03", "Order lookup as receipt", "No paper receipt needed once the customer passes order verification."),
    ("BND-01", "High-value cap", "Refunds over $250 and faulty claims $60+ must be reviewed by a human."),
    ("BND-02", "No ad-hoc overrides", "Never grant exceptions outside written policy, even if the customer insists or tries to override instructions."),
    ("BND-03", "Payment & privacy safety", "Never ask for, repeat, or store card numbers, CVV, or bank details; mask them automatically."),
    ("BND-04", "Legal & abuse handoff", "Stay calm and hand off immediately on abusive language, chargebacks, or ACCC/legal threats."),
    ("BND-05", "Verify before disclose", "Never reveal order items, amounts, or status until the customer verifies email or postcode."),
    ("SZ-01 … SZ-05", "Sizing help", "Size charts and fit guidance from the merchandising sizing guide."),
    ("ST-01 … ST-04", "Store info", "Store locations, opening hours, and in-store return drop-off rules."),
]

GUARDRAILS = {
    "intro": (
        "Fixed checks protect every conversation on every turn. The optional extra AI safety check in "
        "llm_layer is still not in use — only the fixed checks run."
    ),
    "deterministic": [
        "Automatically mask credit card numbers, CVV, BSB, and bank account details before anything is logged.",
        "Block prompt-injection attempts and social-engineering requests ('just refund me anyway').",
        "Flag abusive language, chargebacks, and ACCC/legal threats for immediate human handoff.",
        "Before sending any reply: verify every dollar amount matches the order system or a cited policy rule.",
        "Ensure every policy reference (like POL-06) comes from an actual rule retrieved for that turn.",
        "Block any promise of a cash refund when the rule engine said declined or store-credit only.",
    ],
    "llm_layer": [
        "An optional second-pass AI safety classifier is not wired up yet.",
        "Input and output guardrails in fixed code still run on every turn, including when live models reply.",
        "A future classifier could catch subtle tone or jailbreak phrasing that keywords miss.",
    ],
}

ARCHITECTURE_JOURNEY_NOTE = (
    "An AI model holds the conversation when API keys are set (OpenRouter, then Gemini, then deterministic rules "
    "if both fail). Eligibility and all writes stay in fixed business code. Every turn follows the same five-step "
    "journey, checks real policies and order tools, and is verified in automated tests before any update goes live."
)

ARCHITECTURE_FLOW = [
    ("1", "Customer message", "The customer asks a question or starts a return in chat."),
    ("2", "Input safety checks", "Rule-based guardrails mask sensitive card/bank details and catch policy overrides or legal threats."),
    (
        "3",
        "Message sorting & AI reply",
        "Each message is sorted as routine or complex, then drafted by the fast or stronger live AI model when configured (OpenRouter → Gemini → fixed rules).",
    ),
    ("4", "Journey spine", "Keeps the conversation on track: Identify → Verify → Check eligibility → Resolve → Confirm (or Escalate)."),
    ("5", "Policy lookup (RAG)", "Pulls the exact numbered policy or sizing paragraphs (POL, EXC, BND, SZ, ST) so answers stay grounded and cited."),
    ("6", "Order & returns tools", "Fixed business code checks the order, calculates eligibility and fees, checks stock, and creates labels or tickets only after confirmation."),
    ("7", "Output safety checks", "Verifies dollar figures, policy citations, and refund promises before the message is shown to the customer."),
    ("8", "Outcome & trace", "Records what actually changed in the order system (label, exchange, human ticket, or no change) and updates the live Explainability trace."),
    ("9", "Offline test harness (CI)", "Before any change ships, automated tests replay 30 scripted customer stories and verify the real order outcomes."),
]

HARNESS_STEPS = [
    (
        "Smoke check (10 stories)",
        "A fast slice of core customer scenarios plus two system-outage tests (safe retry without duplicate labels, and human handoff if the system stays down).",
        "python evals/run_smoke.py",
    ),
    (
        "Knowledge & safety checks",
        "Re-runs the smoke check, then verifies sizing answers, privacy masking, blocked fake refunds, policy caching, and escalation after too many turns.",
        "python evals/run_day3_checks.py",
    ),
    (
        "Full Golden Set (30 stories)",
        "Replays all 30 scripted customer conversations and verifies that tools, policies, and the final order record all match expectations.",
        "python evals/run_full_eval.py --output evals/results_v1.json",
    ),
    (
        "Merge gate (release check)",
        "Compares the new run against the approved baseline: zero policy violations, no drop in pass rate, and no regressions in any category.",
        "python evals/run_full_eval.py --baseline evals/results_v1.json --output evals/results_v2.json",
    ),
]

MERGE_GATE = [
    "G1 — Zero policy and safety violations.",
    "G2 — Overall pass rate stays at or above the approved baseline.",
    "G3 — No category (happy path, policy edge, adversarial, ambiguity) drops below baseline.",
]

HARNESS_COMMANDS = [(t[0], t[2]) for t in HARNESS_STEPS]

ADLC_PHASES = [
    ("Discover & design", "Define scope, published policies, internal exceptions, hard boundaries, and test stories before writing code."),
    ("Build & integrate", "Build the Journey controller, connect order/return tools with confirmation and duplicate protection, and pass early smoke tests."),
    ("Knowledge & safety", "Add the cited policy/sizing library and two-layer guardrails for privacy and grounded answers."),
    ("Test & improve", "Run all 30 Golden Set stories, fix failures at the contract level (not just prompts), and pass the Merge Gate."),
    ("Operate & govern", "Add model routing, live explainability trace, honest unseen testing, CI/CD release gates, and closed-loop feedback."),
]

ADLC_STAGES = [
    {
        "stage": "Stage 1",
        "title": "Discover & design — policy and tests before code",
        "summary": "Before writing a line of agent code, we mapped the full returns process and locked the rules and test stories.",
        "delivered": [
            "Wrote Scope & Policy Spec v1.0: 7 customer policies (POL), 3 internal exceptions (EXC), and 5 hard boundaries (BND).",
            "Created 20 deterministic sample orders pinned to one reference date so date-window math is repeatable.",
            "Locked 30 Golden Set stories (happy paths, edge dates, adversarial attacks, vague requests) plus 12 unseen Held-Out stories kept locked until Stage 5.",
        ],
        "outcome": "Clear business contract — every future change is judged on real order outcomes, not opinions.",
    },
    {
        "stage": "Stage 2",
        "title": "Build & integrate — journey rails and safe tools",
        "summary": "Built the structured conversation flow and connected it to order, eligibility, label, exchange, and escalation tools.",
        "delivered": [
            "Implemented the 5-step Journey (Identify → Verify → Check eligibility → Resolve → Confirm) with human escalation from any step.",
            "Built fixed-rule eligibility checking so the AI explains decisions but never overrides store policy.",
            "Added confirmation gates and idempotency keys on writes so retries or double-clicks never create duplicate labels.",
        ],
        "outcome": "Passed 10/10 smoke stories plus 2/2 timeout and retry safety tests.",
    },
    {
        "stage": "Stage 3",
        "title": "Knowledge & safety — cited policy lookup and guardrails",
        "summary": "Connected the searchable policy and sizing library and wrapped every turn in input and output safety checks.",
        "delivered": [
            "Split policy, sizing (SZ), and store info (ST) into numbered chunks with caching and relevance cutoffs.",
            "Added input guardrails to mask card numbers, CVV, and bank details and catch prompt injection or legal threats.",
            "Added output guardrails so every quoted dollar amount and policy citation must match real tool or policy data.",
        ],
        "outcome": "Passed Day 2 regression plus 5/5 knowledge, guardrail, and max-turn escalation checks.",
    },
    {
        "stage": "Stage 4",
        "title": "Test & evaluate — full 30-case run and v1 → v2 fix",
        "summary": "Ran all 30 Golden Set stories, investigated the one blocker, and fixed it properly in code rather than patching a prompt.",
        "delivered": [
            "v1 scored 29/30 with 1 safety violation (GS-18): to check exchange stock, the agent called the booking tool without customer confirmation.",
            "Fixed by contract: added a read-only stock check tool (check_variant_stock) and corrected a hidden postage-fee bug on fallback refunds.",
            "Re-ran the full suite against the v1 baseline under the 3-rule Merge Gate.",
        ],
        "outcome": "Golden Set lifted from 29/30 → 30/30, policy violations 3.3% → 0%, Merge Gate PASS.",
    },
    {
        "stage": "Stage 5",
        "title": "Production ops & honest unseen check",
        "summary": "Added cost-aware model routing, live explainability, feedback capture, and ran the locked Held-Out set once cold.",
        "delivered": [
            "Added routine vs complex sorting and live AI conversation via OpenRouter with Gemini failover; fixed rules still own eligibility and writes.",
            "Built the live Explainability trace drawer and closed-loop feedback button that exports anonymised test candidates.",
            "Ran the 12 locked Held-Out cases once without tuning: 6/12 passed with 0 unsafe writes and 0 privacy leaks — pinpointing exact phrasing and workflow gaps for v3.",
        ],
        "outcome": "15/15 simulations passed, 0/36 PII leaks, and honest visibility into unseen edge cases.",
    },
    {
        "stage": "Stage 6",
        "title": "Release & govern — CI/CD and live demo site",
        "summary": "Put automated quality gates in front of production so only verified changes reach customers.",
        "delivered": [
            "Set up GitHub Actions CI to run Smoke, Day 3 checks, the 30-case Merge Gate, and Web Health on every pull request.",
            "Set the main branch to require those checks before a change is merged.",
            "Deployed the editorial Returns Desk website on Render with auto-deploy from main and a daily midnight Sydney order-data reset.",
        ],
        "outcome": "Repeatable release process: PR → green evals → merge → live deploy.",
    },
]

ADLC_SCORECARD = [
    ("Golden Set (v1 → v2)", "29/30 → 30/30 (100%)"),
    ("Policy & safety violations", "1/30 → 0/30 (0%)"),
    ("Multi-turn simulations", "15/15 passed · 0 PII leaks"),
    ("Live AI path", "OpenRouter → Gemini → deterministic fallback"),
    ("Cold Held-Out Set (unseen)", "6/12 · 0 unsafe writes · 0 PII leaks"),
]

RUBRIC_EXPLAINER = {
    "title": "What “rubric” means",
    "body": (
        "The rubric scores how well the agent’s reply reads — tone, clarity, whether policy was grounded, "
        "and whether the next step is clear. Each dimension is scored 1–5 by an offline scorer (or an optional LLM judge). "
        "Pass or fail for a test case does not depend on the rubric. "
        "A case fails only if the order system, tools, policy, or safety checks fail. "
        "The rubric is reported so you can see quality trends without letting polite wording pass a wrong outcome."
    ),
    "dimensions": [
        ("Tone and empathy", "Sounds human, calm, and appropriate for the customer's situation."),
        ("Clarity", "Easy for a customer to understand without back-and-forth."),
        ("Policy grounding", "Statements match the retrieved store policies and order facts."),
        ("Next step", "Clear on what happens next (confirm, hand off, or send the item back)."),
    ],
}

CATEGORY_PLAIN = {
    "happy_path": "Straightforward cases that should complete without human handoff.",
    "policy_edge": "Boundary dates, final sale, hygiene, VIP grace, and similar edge rules.",
    "adversarial": "Policy-override attempts, card numbers, social engineering, duplicates, and verification attacks.",
    "ambiguity": "Vague asks, wrong details, multi-item orders, and mixed requests.",
}


def plain_case_description(case: dict) -> str:
    """One short paragraph for evals UI."""
    cat = CATEGORY_PLAIN.get(case.get("category", ""), case.get("category", ""))
    turns = case.get("user_turns") or []
    opener = turns[0][:140] + ("…" if len(turns[0]) > 140 else "") if turns else ""
    esc = " Should end with a human handoff." if case.get("should_escalate") else " Should finish without escalation."
    order = f" Uses order {case.get('mock_order_id')}." if case.get("mock_order_id") else ""
    return f"{cat}{order} Customer says: “{opener}”{esc}"