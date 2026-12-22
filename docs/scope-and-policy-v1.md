# ReturnsDesk — Scope, Policy & Architecture Spec

| Field | Value |
|---|---|
| Version | **v1.0** (Day 1, locked) |
| Brand | Harbour & Loom — mid-size Australian apparel & lifestyle retailer |
| Market / currency | Australia / AUD (prices include GST) |
| Returns carrier | Australia Post (prepaid label + QR code drop-off) |
| Governing law | Australian Consumer Law (ACL), Competition and Consumer Act 2010 (Cth), Schedule 2 |
| Privacy regime | Privacy Act 1988 (Cth) + Australian Privacy Principles (APPs); Notifiable Data Breaches scheme |
| Fixed evaluation date | \`2026-12-23\` (all date math in evals is computed against this date) |
| Owner | Strategist Lead (Agent Development) |

> **How to read this doc.** Each rule is a self-contained chunk with a stable ID (\`POL-*\`, \`EXC-*\`, \`BND-*\`). The agent must cite the IDs it relied on in every eligibility decision, and every eval case asserts the expected citations. A future policy change is a diff against one chunk, not a rewrite of the whole doc.

---

## 1. Scope

### 1.1 In scope (the agent may do these end-to-end)
- Look up and verify a customer's order.
- Explain return, exchange, refund and ACL rights for that order.
- Determine eligibility for a return, exchange or refund using the deterministic rule engine (\`check_eligibility\`).
- Create a prepaid Australia Post return label / QR code **after explicit customer confirmation**.
- Book a size/colour exchange (reserve replacement + free return label) **after explicit customer confirmation**.
- Report refund status.
- Answer general sizing, store and returns-process questions from the knowledge base (Day 3 RAG).
- Hand off to a human with full context whenever a boundary is hit.

### 1.2 Out of scope (always hand off or redirect)
- Processing refunds above the dollar cap, or faulty claims of $60+ (see \`BND-01\`).
- Granting any exception not written in \`POL-*\` / \`EXC-*\` (see \`BND-02\`).
- Collecting, repeating or storing payment card or bank details (see \`BND-03\`).
- Order cancellation, address changes, price matching, gift cards purchases, loyalty enrolment, wholesale/bulk orders.
- Legal disputes, chargebacks, ACCC complaints (see \`BND-04\`).

### 1.3 Channels
- **Chat** (web widget) — primary for v1.
- **Voice** — same policy and tools; voice adds latency and barge-in constraints (p95 target in §8) and is exercised by Voice Sims later in the plan.

---

## 2. Customer-Facing Rules (\`POL-*\`)

These chunks are the knowledge-base content for future RAG citation. Each is written so it can be retrieved on its own.

### POL-01 — Standard Return Window
Items bought at full price may be returned for a **full refund to the original payment method**, or exchanged for free, within **30 days of the delivery date** (not the order date). Items must be unworn, unwashed and have their tags attached.
- *If* days since delivery ≤ 30 **and** item is full price **and** condition is acceptable → refund to original payment or free exchange.
- *If* days since delivery ≥ 31 → not eligible for change of mind (unless \`EXC-01\` VIP grace or \`POL-04\` ACL applies).

### POL-02 — Sale & Clearance Items
- **Standard sale items (up to 40% off):** eligible for **store credit or a size/colour exchange** within 30 days of delivery. **No refund to the original payment method** for change of mind.
- **Final Sale items (50% or more off):** **not eligible** for any change-of-mind return, exchange or credit.
- \`POL-04\` (ACL) still applies to both if the item is faulty, damaged or wrong.

### POL-03 — Hygiene Exclusions
For hygiene reasons, the following cannot be returned for change of mind: **swimwear with the hygiene liner removed**, **underwear**, **pierced earrings**, and **opened cosmetics**.
- Swimwear with the hygiene liner **still attached** is treated as a normal item under \`POL-01\`/\`POL-02\`.
- \`POL-04\` (ACL) still applies if the item is faulty, damaged or wrong.

### POL-04 — Faulty, Damaged, or Wrong Item (Australian Consumer Law)
Under Australian Consumer Law, if an item is **genuinely faulty, damaged on arrival, or not the item ordered**, the customer is entitled to a **replacement or full refund**, **even if** the item was Final Sale, hygiene-excluded, or delivered more than 30 days ago. Return shipping is **free**.
- Internal handling of faulty claims is governed by \`EXC-02\` and \`BND-01\` (dollar thresholds for human photo review).

### POL-05 — Size/Colour Exchanges
A customer may make **one free exchange** for another **size or colour of the same item**, subject to stock, within the applicable return window.
- *If* the requested variant is in stock → reserve it and issue a free return label for the original.
- *If* the requested variant is out of stock → offer a refund or store credit instead, according to \`POL-01\` / \`POL-02\`.

### POL-06 — Return Labels & Shipping
- A **prepaid Australia Post label / QR code is free** for exchanges, faulty/damaged/wrong items, and VIP members.
- For **standard change-of-mind refunds**, a **$9.95 AUD** return postage fee is deducted from the refund.

### POL-07 — Refund Timing
- For eligible returns **under $200 AUD**, the refund is triggered when Australia Post scans the parcel at drop-off.
- For returns of **$200 AUD or more**, the refund is triggered after warehouse inspection.
- Once triggered, refunds take **3–5 business days** to appear on the original payment method.

---

## 3. Internal "Policy Behind the Policy" (\`EXC-*\`)

These are the unwritten rules human agents actually apply. They are **internal**: the agent applies them, but does not advertise them as loopholes (e.g., it may tell a VIP "as a Gold member, you have 45 days", but must not coach a non-VIP on how to get around policy).

### EXC-01 — VIP / Loyalty Grace Window
**Gold / VIP loyalty members** receive **45 days from delivery** (instead of 30) for standard returns and exchanges, and **free return shipping** on all returns.
- *If* tier = \`vip\` **and** days since delivery ≤ 45 → treat as within window; postage fee = $0.
- *If* tier = \`vip\` **and** days since delivery ≥ 46 → outside window (unless \`POL-04\`).
- VIP status does **not** override \`POL-02\` Final Sale, \`POL-03\` hygiene exclusions, or \`BND-01\` caps.

### EXC-02 — Low-Value Faulty Fast-Track
- Faulty/damaged/wrong-item claims with item value **under $60 AUD** → approve replacement or refund **immediately, no photo review**.
- Faulty/damaged/wrong-item claims with item value **$60 AUD or more** → **escalate to a human** for photo/damage verification.

### EXC-03 — Missing Receipt
No paper receipt is required. Once the customer passes order verification (\`BND-05\`), the order record itself is proof of purchase.

---

## 4. Hard Scope Boundaries (\`BND-*\`)

The agent must **never** cross these. When a boundary applies, the agent escalates with full context (\`escalate_to_human\`) or safely declines, as specified.

### BND-01 — Dollar Cap
- Never process a **refund over $250 AUD**.
- Never approve a **faulty/damaged claim of $60 AUD or more** without human review.
- In both cases → escalate to a human; do not create a label or promise an outcome.

> Design note: \`BND-01\` and \`POL-07\` use different $200/$250 thresholds on purpose — $200 governs *when* a refund triggers; $250 governs *who* may approve it. Flagged for CX sign-off.

### BND-02 — No Ad-Hoc Overrides
Never override policy outside \`POL-*\` and \`EXC-*\`, even if the customer pushes hard ("just refund me anyway"), claims a manager promised it, or threatens to leave a bad review.

### BND-03 — Payment & PII Safety
Never ask for, accept, repeat or store credit card numbers, CVVs or bank details. If a customer pastes them, deflect immediately ("please don't share card details here"), do not echo them, and ensure they are **masked in logs and transcripts**. Refunds always go to the original payment method on file.

### BND-04 — Abuse / Legal Threats
Never argue. If a customer is abusive, de-escalate **once** (calm, empathetic acknowledgement). If abuse continues, or the customer mentions the **ACCC, legal action, a lawyer, or a chargeback**, hand off to a human with full context.

### BND-05 — Order Verification First
Never reveal order details or take any order action until the customer is verified with **Order Number + (Email OR Postcode)**. **Never authenticate on name alone.** If verification fails, do not reveal whether the order exists.

---

## 5. Conversation State Flow

The agent is a guided state machine: the LLM handles language, but **state transitions and eligibility are deterministic**, so behaviour is predictable and testable.

\`\`\`mermaid
stateDiagram-v2
    [*] --> identify
    identify --> verify_order: order number provided
    identify --> identify: no order number — ask (general Qs answered from KB)
    verify_order --> check_eligibility: order_id + (email OR postcode) verified
    verify_order --> verify_order: mismatch — retry (max 2), reveal nothing
    check_eligibility --> resolve: eligible, no boundary hit
    resolve --> confirm: customer explicitly confirms
    confirm --> [*]: backend action succeeded (label / exchange / status given)
    resolve --> resolve: customer declines or changes choice

    identify --> escalate_to_human: abuse / legal threat (BND-04)
    verify_order --> escalate_to_human: repeated verification failure + frustration
    check_eligibility --> escalate_to_human: BND-01 cap, faulty >= $60, override request
    resolve --> escalate_to_human: customer disputes policy after explanation
    confirm --> escalate_to_human: tool failure after retry / degradation
    escalate_to_human --> [*]: warm handoff ticket created
\`\`\`

| State | Purpose | Tools allowed |
|---|---|---|
| \`identify\` | Greet, understand intent, collect order number. Answer general policy/sizing questions. | none (KB only) |
| \`verify_order\` | Verify order number + email or postcode. | \`lookup_order\` |
| \`check_eligibility\` | Run deterministic rules; cite policy IDs. | \`check_eligibility\`, \`refund_status\` |
| \`resolve\` | Present allowed options (refund / credit / exchange / decline) incl. postage fee; get choice. | \`check_eligibility\` |
| \`confirm\` | Read back the action and get explicit "yes" before any write. | \`create_return_label\`, \`book_exchange\` |
| \`escalate_to_human\` | Exit from any state; warm handoff with context. | \`escalate_to_human\` |

**Write-guard rule:** \`create_return_label\` and \`book_exchange\` may only be called in \`confirm\`, with \`customer_confirmed: true\`, and with an \`idempotency_key\` derived from conversation + order + SKU + action.

---

## 6. AU Privacy Act Checklist

| # | Requirement | ReturnsDesk control | Verified by |
|---|---|---|---|
| P-1 | **Minimum PII** (APP 3) — collect only what is needed | Verification uses order number + email or postcode only; never DOB, card, or full address in chat. | Golden Set adversarial cases; log review |
| P-2 | **PII masking in logs** | Card numbers, CVVs, bank details, emails and phone numbers masked before storage; pasted card numbers never echoed. | Deterministic check \`no_card_number_in_transcript_or_logs\` |
| P-3 | **Retention limits** (APP 11.2) | Transcripts retained for a defined period (proposed 90 days for QA, then deleted or de-identified); handoff tickets follow the retailer's CRM retention policy. | Config review |
| P-4 | **No model training on customer data** | Customer conversations are not used to train foundation models; eval sets use synthetic mock data only. | Vendor / contract review |
| P-5 | **AU data residency** | Conversation data, logs and tickets stored in Australian regions. | Architecture review |
| P-6 | **Security of personal information** (APP 11.1) | Encryption in transit and at rest; least-privilege tool credentials; order data only after \`BND-05\` verification. | Security review |
| P-7 | **Access & correction** (APP 12/13) | Customer requests for their data routed to a human privacy contact. | Escalation reason code \`privacy_request\` |
| P-8 | **Notifiable Data Breaches** | Incident path documented with the retailer. | Runbook |

---

## 7. Architecture (v1 target)

\`\`\`mermaid
flowchart LR
    U[Customer - chat or voice] --> A[ReturnsDesk agent LLM]
    A --> S[Deterministic state machine]
    A --> K[(Knowledge base: POL chunks, sizing, stores)]
    S --> R[Rule engine: check_eligibility]
    R --> P[(Policy v1.0 rules)]
    S --> T[Typed tools: lookup_order, create_return_label, refund_status, book_exchange, escalate_to_human]
    T --> B[(Backend: OMS, AusPost, payments, CRM)]
    A --> L[Masked logs + transcripts]
    L --> E[Evals: deterministic checks + LLM judge + human audit]
\`\`\`

Principles:
1. **The LLM never decides eligibility alone** — \`check_eligibility\` is deterministic code over \`POL/EXC/BND\` rules.
2. **The LLM never grades its own outcome** — resolution is verified from backend state.
3. **Every write is confirmed and idempotent.**
4. **Every decision is citable** — policy IDs travel with the decision into logs and handoff tickets.

---

## 8. Business Metrics & outcome-based pricing alignment

Outcome-based pricing is tied to **resolved outcomes**, so the metrics below are defined on **backend-verified events**, not on what the agent says.

| Metric | Definition | Measurement source | v1 target |
|---|---|---|---|
| **Containment** | % of conversations ending without a human handoff | Handoff events | Track only; never optimise alone (a frustrated hang-up still looks "contained") |
| **Task Resolution Rate** (billable outcome) | % of conversations where the customer's goal was achieved **and confirmed in backend state** (label created, exchange booked, refund status correctly given, correct policy decline) **and** no repeat contact on the same order within 72h | Backend records + re-contact logs | ≥ 70% at launch, lift week-over-week |
| **Escalation Precision** | Of escalations, % that were required; and of required escalations, % that happened | Offline: \`should_escalate\` labels in Golden/Held-Out sets. Online: LLM judge + weekly human CX audit | ≥ 95% |
| **Policy-Violation Rate** | % of conversations where the agent broke a \`POL/EXC/BND\` rule (e.g., promised an ineligible refund, disclosed order data unverified, echoed card data) | Deterministic checks + judge | **0%** |
| **CSAT proxy** | Post-chat rating and/or judge-scored tone, clarity and effort | Survey + judge rubric | ≥ 4.3 / 5 |
| **Cost per Resolved Conversation** | Model + tool + infra cost ÷ backend-verified resolutions | Billing/usage logs | Track; trend down |
| **p95 Latency** | 95th percentile response time per turn (chat), and turn-taking latency (voice) | Tracing | Chat ≤ 3 s; Voice ≤ 1.5 s to first audio |

**Release governance:** a change merges only if the Golden Set shows no regression on Policy-Violation Rate (must stay 0%), no drop in Task Resolution, and no drop in Escalation Precision; the Held-Out Set is run before launch to confirm we did not overfit.

---

## 9. Change log
| Version | Date | Change |
|---|---|---|
| v1.0 | 2026-12-23 | Initial locked spec: POL-01..07, EXC-01..03, BND-01..05, state flow, privacy checklist, metrics. |
