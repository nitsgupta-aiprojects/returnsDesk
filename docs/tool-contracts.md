# ReturnsDesk — Typed Tool Contracts (v1.0)

Machine-readable schemas: [\`src/contracts/tool_schemas.json\`](../src/contracts/tool_schemas.json). Policy reference: [\`docs/scope-and-policy-v1.md\`](scope-and-policy-v1.md).

## Design principles
1. **Typed in, typed out.** Every tool has a JSON Schema for inputs and outputs, and a closed list of error codes. The agent never parses free text from a backend.
2. **Reads vs writes.** \`lookup_order\`, \`check_eligibility\` and \`refund_status\` are reads. \`create_return_label\`, \`book_exchange\` and \`escalate_to_human\` are writes.
3. **Idempotency on every write.** Every write requires an \`idempotency_key\` (e.g. \`<conversation_id>:<order_id>:<sku>:<action>\`). A retry or double-click with the same key returns the original result with \`already_existed: true\` and never creates a second label, reservation or ticket.
4. **Explicit confirmation on customer-impacting writes.** \`create_return_label\` and \`book_exchange\` require \`customer_confirmed: true\`, which the runtime sets only after the customer says yes in the \`confirm\` state.
5. **Verification gate.** Any tool that reads or changes order data refuses (\`ORDER_NOT_VERIFIED\`) unless \`lookup_order\` succeeded for that order in this conversation (\`BND-05\`).
6. **Deterministic eligibility.** \`check_eligibility\` is a rule engine, not an LLM call. The LLM explains its result; it never overrides it.
7. **Graceful degradation.** Each tool has a timeout. Reads retry once. Writes retry only with the **same** idempotency key. After repeated failure the agent escalates with \`system_unavailable\` and never guesses or promises an outcome.

## Where the contracts come from
About 80% is a reusable retail-returns blueprint (lookup, eligibility, label, refund status, exchange, escalate). Discovery with the retailer's engineers maps each shape to their real systems: order management (e.g. Shopify), Australia Post eParcel for labels, the payment provider for refunds, and the CRM/ticketing tool (e.g. Zendesk) for handoffs.

## Summary

| # | Tool | Kind | Idempotency key | Confirmation | Timeout | Key errors |
|---|---|---|---|---|---|---|
| 1 | \`lookup_order\` | read | — | — | 3,000 ms | \`ORDER_NOT_FOUND\`, \`VERIFICATION_FAILED\`, \`VERIFICATION_REQUIRED\`, \`TIMEOUT\` |
| 2 | \`check_eligibility\` | read | — | — | 1,500 ms | \`ORDER_NOT_VERIFIED\`, \`ITEM_NOT_IN_ORDER\`, \`ORDER_NOT_DELIVERED\`, \`INVALID_REASON\`, \`TIMEOUT\` |
| 3 | \`create_return_label\` | write | required | required (\`true\`) | 5,000 ms | \`CONFIRMATION_REQUIRED\`, \`INELIGIBLE\`, \`ESCALATION_REQUIRED\`, \`RETURN_ALREADY_EXISTS\`, \`IDEMPOTENCY_CONFLICT\`, \`TIMEOUT\` |
| 4 | \`refund_status\` | read | — | — | 3,000 ms | \`ORDER_NOT_VERIFIED\`, \`ORDER_NOT_FOUND\`, \`TIMEOUT\` |
| 5 | \`book_exchange\` | write | required | required (\`true\`) | 5,000 ms | \`OUT_OF_STOCK\`, \`INELIGIBLE\`, \`CONFIRMATION_REQUIRED\`, \`TIMEOUT\` |
| 6 | \`escalate_to_human\` | write | required | not required | 4,000 ms | \`MISSING_IDEMPOTENCY_KEY\`, \`IDEMPOTENCY_CONFLICT\`, \`INVALID_PAYLOAD\`, \`TIMEOUT\` |

---

## 1. \`lookup_order\` (read)
Verifies the customer and returns the order.

**Input**
| Field | Type | Required | Notes |
|---|---|---|---|
| \`order_id\` | string \`HL-#####\` | yes | |
| \`email\` | string (email) | one of email / postcode | \`BND-05\` |
| \`postcode\` | string (4 digits) | one of email / postcode | \`BND-05\` |

**Output (success):** \`order\` with \`verified: true\`, \`customer_tier\` (\`standard\` | \`vip\`), \`order_status\`, \`delivery_date\` (null if not delivered), \`items[]\` (\`sku\`, \`name\`, \`price_aud\`, \`sale_type\` = \`full_price\` | \`sale\` | \`final_sale\`, \`hygiene_category\`, \`stock_variants[]\`), \`return_status\`, \`refund_status\`.

**Errors & behaviour**
| Code | Retryable | Agent behaviour |
|---|---|---|
| \`ORDER_NOT_FOUND\` | no | Ask the customer to re-check details; never confirm whether an order exists. |
| \`VERIFICATION_FAILED\` | yes | Reveal nothing; allow up to 2 retries, then offer handoff. |
| \`VERIFICATION_REQUIRED\` | yes | Only order number or name given — ask for email or postcode. |
| \`TIMEOUT\` | yes | Retry once; then apologise and escalate \`system_unavailable\`. |

## 2. \`check_eligibility\` (read, deterministic rule engine)
**Input:** \`order_id\`, \`sku\`, \`reason\` (\`change_of_mind\` | \`wrong_size\` | \`faulty_damaged\` | \`wrong_item\`), \`current_date\` (evals use \`2026-12-23\`), optional \`requested_variant_sku\`, optional \`hygiene_liner_removed\`.

**Output:** \`eligible\` (bool), \`allowed_resolutions[]\` (\`refund\` | \`store_credit\` | \`exchange\` | \`escalate\`), \`postage_fee_aud\` (0 or 9.95), \`escalation_required\` (bool), \`escalation_reason\`, \`policy_citations[]\` (\`POL-*\`/\`EXC-*\`/\`BND-*\`), \`days_since_delivery\`, \`decline_reason\`.

**Rule order (first match wins within each branch):**
1. Not delivered → \`ORDER_NOT_DELIVERED\`.
2. Reason \`faulty_damaged\` or \`wrong_item\` → \`POL-04\` applies regardless of sale type, hygiene or window. Item < $60 → approve (\`EXC-02\`); item ≥ $60 → escalate (\`EXC-02\`, \`BND-01\`).
3. Change of mind / wrong size: \`POL-03\` hygiene exclusion → decline; \`POL-02\` Final Sale → decline.
4. Window: standard ≤ 30 days (\`POL-01\`); VIP ≤ 45 days (\`EXC-01\`); otherwise decline.
5. \`POL-02\` standard sale → \`store_credit\` or \`exchange\` only.
6. Refund for change of mind > $250 → escalate (\`BND-01\`).
7. Postage: $9.95 for standard change-of-mind refunds; $0 for exchanges, faulty/wrong items and VIP (\`POL-06\`, \`EXC-01\`).
8. Exchange variant out of stock → remove \`exchange\` from allowed resolutions and offer refund/credit (\`POL-05\`).

## 3. \`create_return_label\` (write)
**Input:** \`order_id\`, \`sku\`, \`resolution\` (\`refund\` | \`store_credit\`), \`idempotency_key\` (**required**), \`customer_confirmed: true\` (**required**).

**Output:** \`return_id\`, \`tracking_number\`, \`qr_url\`, \`postage_fee_aud\`, \`already_existed\` (true on idempotent replay).

**Backend effect:** sets \`return_status = label_created\`; sets \`refund_status = pending_dropoff\` for refunds (or marks store credit pending).

**Degradation:** on \`TIMEOUT\`, retry with the **same** key; if the label was already created, the replay returns it with \`already_existed: true\`. Never retry with a new key.

## 4. \`refund_status\` (read)
**Input:** verified \`order_id\`.
**Output:** \`refund_state\` (\`pending_dropoff\` | \`in_transit\` | \`warehouse_inspection\` | \`issued\` | \`none\`), \`amount_aud\`, \`eta_business_days\` (e.g. \`"3-5"\`), \`trigger\` (\`auspost_dropoff_scan\` | \`warehouse_inspection\`).
**Degradation:** retry once; never invent a refund state.

## 5. \`book_exchange\` (write)
**Input:** \`order_id\`, \`original_sku\`, \`replacement_sku\`, \`idempotency_key\` (**required**), \`customer_confirmed: true\` (**required**).
**Output:** \`exchange_id\`, \`reserved_sku\`, \`return_id\`, \`tracking_number\`, \`qr_url\`, \`postage_fee_aud: 0\`, \`already_existed\`.
**Errors:** \`OUT_OF_STOCK\` → offer another variant or refund/credit (\`POL-05\`); \`INELIGIBLE\` → explain with citation; \`TIMEOUT\` → retry with same key.

## 6. \`escalate_to_human\` (write)
**Input:** \`reason_code\`, \`sentiment\` (\`calm\` | \`confused\` | \`frustrated\` | \`angry\` | \`distressed\`), \`verified_order_id\` (or null), \`customer_summary\`, \`agent_reasoning_summary\`, \`policy_citations[]\`, \`transcript_ref\` (masked transcript), \`idempotency_key\` (**required**).
**Output:** \`ticket_id\`, \`queue\` (\`returns_specialist\` | \`priority_complaints\` | \`privacy\`), \`estimated_wait_minutes\`, \`already_existed\`.
**Why warm:** the human receives the full context so the customer never repeats themselves — a key driver of CSAT on escalations.

## Contract → eval linkage
Each Golden Set / Held-Out case lists \`expected_tool_calls\` and \`expected_backend_state\`. The Day 2 harness will assert that write calls carried an \`idempotency_key\`, that customer-impacting writes had \`customer_confirmed: true\`, and that the backend end-state matches — the agent development "verify the outcome in the system, not in the chat".
