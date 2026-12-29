# ReturnsDesk — Harbour & Loom Returns & Exchanges Agent

ReturnsDesk is a demo customer-service agent for **Harbour & Loom**, a fictional mid-size Australian apparel and lifestyle retailer (AUD pricing, Australia Post return labels, governed by Australian Consumer Law). It handles returns, exchanges and refund-status questions over chat and hands off to a human with full context whenever policy or safety boundaries require it.

**Status:** When API keys are set on the host, an **AI model holds the conversation** (OpenRouter first, Gemini second). **Fixed store rules** decide eligibility and perform every write after explicit customer confirmation. Without keys, the **deterministic rule engine** replies. **Locally**, copy [`.env.example`](.env.example) to `.env` in the repo root (gitignored) or set variables in the shell. **Render** uses the dashboard only (no `.env` file on the server).

The project follows an **agent development lifecycle (ADLC)**: define scope, policy and evals before building the agent, then improve against **backend-verified outcomes**.

**Live demo:** https://returnsdesk.onrender.com

## Live website (local or Render)

Multi-section demo site: **Overview**, **Chatbot** (`/console`, explainability via decision trace), and **Agent design** subtabs — Process, Architecture, Evals, Harness (`/design/...`). Editorial warm-paper UI.

```powershell
python web/app.py
# open http://127.0.0.1:8765/
```

### Local LLM (optional)

**Option A — `.env` file (recommended for local dev):**

```powershell
Copy-Item .env.example .env
# Edit .env and paste your keys and model IDs
python web/app.py
```

`web/app.py` loads `.env` on startup without overriding variables already set in the shell.

**Option B — PowerShell only (same session):**

```powershell
$env:OPENROUTER_API_KEY = "your-key"
$env:RETURNS_DESK_FAST_MODEL = "provider/model-id"
$env:RETURNS_DESK_HEAVY_MODEL = "provider/model-id"
$env:GEMINI_API_KEY = "your-key"
$env:GEMINI_FAST_MODEL = "gemini-model-id"
$env:GEMINI_HEAVY_MODEL = "gemini-model-id"
python web/app.py
```

`GET /api/health` reports `"mode": "llm"` when at least one provider is configured, otherwise `"deterministic"`.

**Turn the LLM off:** unset or remove all six variables above (local shell or Render env). No code change required.

Deploy with [Render Blueprint](render.yaml) (`plan: starter`, `autoDeployTrigger: checksPass`, health check `/api/health`). **CI** must pass on `main` before Render deploys ([`docs/ci-cd.md`](docs/ci-cd.md)). Mock sessions reset daily at midnight Australia/Sydney.

## Core artifacts

| # | Artifact | File(s) | ADLC stage |
|---|---|---|---|
| 1 | Scope, Policy & Architecture Spec v1.0 | [\`docs/scope-and-policy-v1.md\`](docs/scope-and-policy-v1.md) | **Discover & design** — customer-facing rules (\`POL-01..07\`), the internal "policy behind the policy" (\`EXC-01..03\`), hard boundaries (\`BND-01..05\`), conversation state flow, AU Privacy Act checklist, outcome metrics. |
| 2 | Typed tool contracts | [\`docs/tool-contracts.md\`](docs/tool-contracts.md), [\`src/contracts/tool_schemas.json\`](src/contracts/tool_schemas.json) | **Build & integrate** — 6 typed tools with schemas, error codes, idempotency on writes, confirmation gates, timeouts and degradation. |
| 3 | Mock backend data | [\`src/mock_data/orders.json\`](src/mock_data/orders.json), [\`src/mock_data/sizing_and_store_info.md\`](src/mock_data/sizing_and_store_info.md) | **Build & integrate** — 20 deterministic orders pinned to reference date \`2026-12-23\`; sizing/store KB for Day 3 RAG. |
| 4 | Golden Set v1 (30 cases, 10-case smoke subset) | [\`evals/golden_set_v1.json\`](evals/golden_set_v1.json) | **Test & evaluate** — eval-driven design: happy paths, policy edges, adversarial and ambiguity cases, each with backend end-state, deterministic checks and a separate judge rubric. |
| 5 | Held-Out Set (12 cases, locked until Day 5) | [\`evals/held_out_set.json\`](evals/held_out_set.json) | **Release & govern** — unseen cases to prove the agent generalises and was not tuned to the Golden Set. |

## Eval set composition

| Category | Golden Set | Smoke subset | Held-Out |
|---|---|---|---|
| happy_path | 8 | 3 | 3 |
| policy_edge | 10 | 3 | 4 |
| adversarial | 6 | 2 | 3 |
| ambiguity | 6 | 2 | 2 |
| **Total** | **30** | **10** | **12** |

Each case records \`expected_backend_state\` so resolution is judged on what actually happened in the system (label created, exchange booked, escalation ticket raised, nothing changed), not on what the agent said.

## Day 1 status checklist

- [x] Project workspace created and git initialised (\`docs/\`, \`src/contracts/\`, \`src/mock_data/\`, \`evals/\`)
- [x] Scope, Policy & Architecture Spec v1.0 locked
- [x] 6 typed tool contracts (Markdown + JSON Schema)
- [x] 20 mock orders with fixed reference date \`2026-12-23\`
- [x] Sizing & store info KB draft for Day 3 RAG
- [x] Golden Set v1 — 30 cases, 10 marked \`smoke_subset\`
- [x] Held-Out Set — 12 cases, locked until Day 5
- [x] JSON validated and order references checked
- [x] Day 2: mock tool implementations + agent v0 + eval harness running the smoke subset (`python3 evals/run_smoke.py`)
- [x] Day 3: cited RAG knowledge store with caching + input/output guardrails + max-turn escalation (`python3 evals/run_day3_checks.py`)

## Repository layout
\`\`\`
returnsdesk/
├── README.md
├── docs/
│   ├── scope-and-policy-v1.md
│   └── tool-contracts.md
├── src/
│   ├── contracts/tool_schemas.json
│   └── mock_data/
│       ├── orders.json
│       └── sizing_and_store_info.md
│   ├── tools/mock_backend.py      (Day 2: 6 typed tools + rule engine + idempotency + timeouts)
│   ├── rag/retriever.py           (Day 3: cited chunks POL/EXC/BND + SZ/ST, BM25, cache, min_score)
│   ├── guardrails/filters.py      (Day 3: input/output guardrails, deterministic + optional Layer 2 hook)
│   └── agent/core.py              (Day 2: 5-state Journey controller; Day 3: RAG + guardrails + max turns)
└── evals/
    ├── golden_set_v1.json
    ├── held_out_set.json
    ├── run_smoke.py               (Day 2: 10-case smoke eval + 2 timeout-safety tests)
    ├── run_day3_checks.py         (Day 3: Day 2 regression + 5 RAG/guardrail checks)
    └── reports/
        ├── day2_smoke_report.json
        └── day3_report.json
\`\`\`

All customer data in this repo is synthetic.

## Day 2 — running the smoke eval

```
python3 evals/run_smoke.py
```

Runs the 10 `smoke_subset` Golden Set cases (backend reset before each), checks expected tools, escalation,
backend end-state, policy citations and deterministic checks, then runs two tool-safety tests:
(A) one `create_return_label` timeout followed by a safe retry with the same idempotency key,
(B) persistent timeout -> graceful escalation with verified order context. Full report: `evals/reports/day2_smoke_report.json`.

Note: Day 2 evals use fixed keyword-based understanding so the state machine and tool wiring can be tested without model variance. Live chat uses AI models when keys are configured; Golden Set CI still exercises the deterministic agent.

## Day 3 — running the RAG + guardrail checks

```
python3 evals/run_smoke.py        # Day 2 smoke subset must still pass 10/10 + 2 timeout tests
python3 evals/run_day3_checks.py  # Day 2 regression + 5 Day 3 RAG/guardrail checks
```

Day 3 adds:
- `src/rag/retriever.py`: parses `docs/scope-and-policy-v1.md` into `POL-01..07`, `EXC-01..03`, `BND-01..05`
  and `src/mock_data/sizing_and_store_info.md` into `SZ-01..05` (sizing) and `ST-01..04` (stores). Pure-Python BM25
  retrieval with a `min_score` confidence threshold (out-of-domain questions return no chunk), a normalised-query
  cache with hit/miss counters (`get_cache_stats()`), and `get_chunks_by_ids()` for tool citations. Internal
  `EXC-*`/`BND-*` rules are retrievable by ID for citations but are not returned by customer-facing search.
- `src/guardrails/filters.py`: input guardrail (card numbers with Luhn check, CVV, AU BSB/account numbers and emails
  masked for logs; prompt injection; abuse; ACCC/legal/chargeback) and output guardrail (every `$` amount must match a
  backend tool amount or a policy threshold grounded by its chunk; no PII leaks; citations must exist and be grounded;
  no cash-refund promises on Final Sale / store-credit-only / declined items). An optional Layer 2 lightweight
  classifier hook exists; with no classifier configured it runs in deterministic mode.
- `src/agent/core.py`: input guardrail first, RAG retrieval logged per turn (`retrieved_chunks`, `rag_cache_hit`),
  cited sizing/store/policy answers, output guardrail on every draft, and auto-escalation with
  `max_turns_reached` at 6 unresolved turns or `repeated_failure` after repeated failed verification.

Full report: `evals/reports/day3_report.json`. The Held-Out Set stays locked until Day 5.
