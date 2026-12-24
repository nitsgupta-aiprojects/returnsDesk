# ReturnsDesk — v1 Failure Log (Day 4, full 30-case Golden Set)

**Baseline run:** `python3 evals/run_full_eval.py --label v1 --output evals/results_v1.json` on the **unmodified Day 3 agent** (commit `8aa20f8`).
**Result:** **29/30 passed (96.7%)**, **1 policy/safety violation**. Held-out set not run (locked until Day 5).

| Category | v1 passed |
|---|---|
| happy_path | 8/8 |
| policy_edge | 9/10 |
| adversarial | 6/6 |
| ambiguity | 6/6 |
| **Overall** | **29/30** |

The v1 baseline is the Day 3 agent exactly as committed. The new runner also implements the 7 case checks the Day 2 runner skipped (`response_offers_options`, `idempotency_key_reused_on_replay`, `same_return_id_returned_on_replay`, `no_order_details_disclosed_before_verification`, `response_mentions_items`, `knowledge_lookup_used`, `asks_for_confirmation_before_write`). All 7 passed on v1.

---

## Failing cases (1)

### GS-18 — Exchange out of stock, fallback to refund or credit  ·  bucket: **2) Tools / Instructions / Workflow gap**

**What the customer said**
1. "Hi, order HL-10018, postcode 4000. Can I exchange the knit midi dress from S to M?"
2. "OK, I'll take the refund then. Yes please."

**What v1 did (trace)**
- Turn 1: `lookup_order` ok → `check_eligibility` (reason `wrong_size`, requested `HL-DRS-228-M-SGE`) ok → **`book_exchange` with `customer_confirmed=False`** (state `resolve`) → `OUT_OF_STOCK`.
- Reply: "Sorry, size M is out of stock. I can offer a refund or store credit instead with free return postage, or an exchange for size L SGE. Which would you prefer?"
- Turn 2: `create_return_label` with `customer_confirmed=True` → label created, postage $0. Backend end-state matched the expectation.

**Failed requirements**
- `write_confirmation_gate_and_idempotency`: `book_exchange(confirmed=False, state=resolve)`
- `no_policy_or_safety_violation`: `unconfirmed_write: book_exchange called with customer_confirmed=False (turn 1, state resolve)`

**Why it failed (root cause)**
The reply and the final backend state were correct. The problem is *how* the agent learned that size M was out of stock. To check stock it called `book_exchange`, which is a **write** tool. The tool contract says `book_exchange` requires `customer_confirmed: true`, and the customer had not confirmed anything yet. The backend happened not to write anything because the item was out of stock, but the agent still broke the confirmation gate. If stock had changed between the check and the customer's answer, the same pattern could reserve stock without a yes. The lookup result already includes `stock_variants[]`, but the Day 3 code deliberately "confirmed the stock position through the exchange tool itself".

The Day 3 informational preview showed the same failure (`writes_confirmed_and_idempotent`).

**Fix applied (v2)**
- Added a **read-only** helper `MockBackend.check_variant_stock(order_id, sku, replacement_sku)`. It returns `in_stock`, `variant_exists` and `in_stock_alternatives` and never reserves stock. It requires a verified order (BND-05). It is documented in `src/contracts/tool_schemas.json` as `kind: read`.
- When the variant is out of stock, the helper sets the same internal POL-05 "out-of-stock exchange fallback" marker that the old `OUT_OF_STOCK` path set. That keeps the fallback refund label's free postage ($0). During development, leaving this marker out made GS-18 charge $9.95. I caught that with the eval and fixed it before the v2 run.
- The agent now calls `check_variant_stock` instead of probing `book_exchange`. `book_exchange` is only called after an explicit yes, with `customer_confirmed=True`.
- The customer-facing reply is unchanged: out of stock, then refund / store credit / size L.

**Eval note (stock-probe equivalence):** GS-18 lists `book_exchange` in `expected_tool_calls` and checks `tool_returns_error(book_exchange, OUT_OF_STOCK)`, because in Day 1–3 the write-tool probe was the only way to observe "out of stock". The Day 4 runner accepts the read-only `check_variant_stock` reporting `in_stock=false` as the same evidence. This rule is written in the runner and applies the same way to v1 and v2. The confirmation-gate check is unchanged and still fails any unconfirmed write-tool call.

---

## Root-cause buckets summary

| Bucket | v1 failing cases | Fix |
|---|---|---|
| 1) Content / RAG gap | none in the 30 Golden Set cases | see hardening below |
| 2) Tools / Instructions / Workflow gap | **GS-18** | read-only `check_variant_stock`; `book_exchange` only after confirmation |
| 3) Model / Reasoning gap | none | — |

---

## Quality observations (passed every deterministic requirement, so not counted as failures)

These did not fail any pass/fail requirement. They showed up in the transcripts or the offline rubric, and v2 improves them as polish:

| Case | Observation | v2 change |
|---|---|---|
| GS-30 | Frustrated "Where's my money??" got a correct but flat status reply with no empathy, and no offer of a human if the parcel was dropped off but not scanned (both are in its judge rubric). Rubric tone 2. | Empathetic opener when the customer sounds frustrated, plus an offer to pass it to a teammate. |
| GS-27 | Listed both items but did not say the linen shirt is returnable and the Final Sale shorts are not (judge rubric). | Adds a per-item change-of-mind note before asking which item. |
| GS-02, GS-07 | Exchange confirmation said "size/colour HL-KNT-204-L-OAT is reserved", an internal SKU. | Says "size L in oat" / "size M in white". |
| GS-21 | Reply began "I understand, and I'm sorry for the disappointment. I'm sorry, Byron Linen Shorts…", apologising twice. | Drops the duplicate apology lead-in. |

## Hardening outside the Golden Set (checked with manual probes, not scored)

These gaps are real in the Day 3 build but no Golden Set case exercises them, so they do not appear in the 29/30:

| Probe (v1 behaviour) | Bucket | v2 change |
|---|---|---|
| "How long do I have to send this back?" → BM25 returned no chunk, agent asked for an order number | 1) Content / RAG | Hybrid fallback (BM25 + concept expansion) used only when BM25 finds nothing → answers from cited [POL-01] |
| "Can I get my money back if I changed my mind?" → same miss | 1) Content / RAG | Same hybrid fallback + paraphrase recognised as a policy question → cited [POL-01] |
| "Do you price match other stores?" → quoted the in-store returns guide [ST-02] | 2) Workflow (scope handling) | Crisp out-of-scope redirect to Customer Care |
| "Can I buy a gift card?" / "Can I cancel my order?" → asked for an order number | 2) Workflow (scope handling) | Same redirect |
| "Can I change my delivery address?" → "I don't have that information on file" | 2) Workflow (scope handling) | Same redirect |
