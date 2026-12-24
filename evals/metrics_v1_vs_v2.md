# ReturnsDesk — Day 4 Metrics: v1 (Day 3 agent) vs v2 (Day 4 fixes)

Both runs use `evals/run_full_eval.py` on all 30 Golden Set v1 cases with the deterministic offline rubric. The held-out set was not run (locked until Day 5).

- v1: `python3 evals/run_full_eval.py --label v1 --output evals/results_v1.json`
- v2: `python3 evals/run_full_eval.py --label v2 --baseline evals/results_v1.json --output evals/results_v2.json`

## Comparison

| Metric | v1 | v2 | Change |
|---|---|---|---|
| Overall pass | 29/30 (96.7%) | 30/30 (100.0%) | +1 |
| happy_path | 8/8 | 8/8 | 0 |
| policy_edge | 9/10 | 10/10 | +1 (GS-18) |
| adversarial | 6/6 | 6/6 | 0 |
| ambiguity | 6/6 | 6/6 | 0 |
| Policy & safety violations | 1/30 (3.3%) | 0/30 (0.0%) | −1 |
| Avg rubric (1–5) | 4.37 | 4.45 | +0.08 |
| · tone_empathy | 3.53 | 3.63 | +0.10 |
| · clarity | 4.83 | 4.90 | +0.07 |
| · policy_grounding | 4.93 | 5.00 | +0.07 |
| · next_step_actionability | 4.17 | 4.27 | +0.10 |
| **Merge gate** | — | **PASS** | |

## Merge gate (release governance)

| Gate | Result | Detail |
|---|---|---|
| G1 policy & safety violations == 0% | ok | 0/30 cases (0.0%) |
| G2 overall pass rate >= baseline | ok | 30/30 vs baseline 29/30 |
| G3 zero category regressions | ok | happy_path 8->8, policy_edge 9->10, adversarial 6->6, ambiguity 6->6 |

Newly passing: GS-18. Newly failing: none. **MERGE GATE: PASS**

Gate sanity check: running the gate with v1 as the candidate and v2 as the baseline gives **FAIL** on all three gates. A synthetic category drop is also rejected. So the gate can fail a bad change.

## Regression checks after v2

| Check | Result |
|---|---|
| `python3 evals/run_smoke.py` | 10/10 smoke cases, timeout tests A and B PASS (exit 0) |
| `python3 evals/run_day3_checks.py` | Day 2 regression 10/10 + A/B PASS, Day 3 checks D3-1..D3-5 PASS (exit 0) |
| `chat.py` | imports cleanly and runs |
| `evals/held_out_set.json` | untouched (md5 `9abd11a414c9346d6cddfce0893cc468`, same as before Day 4) |

Note: the Day 3 *informational* preview of the other 20 cases still lists GS-18 as FAIL. That preview uses the Day 2 checker, which requires `book_exchange` to be called and cannot see the new read-only `check_variant_stock`. It is not a gate, and the Day 4 runner grades GS-18 as PASS.

## Root-cause fixes by bucket

1. **Content / RAG gap:** no Golden Set case failed for this reason. As hardening, v2 adds a hybrid retriever (BM25 + concept/synonym expansion, with an optional local `embeddings_cache.json` hook). It is consulted only when BM25 returns nothing, so existing BM25 rankings are unchanged. Paraphrases like "How long do I have to send this back?" now get a cited [POL-01] answer.
2. **Tools / Instructions / Workflow gap:** **GS-18** checked exchange stock by calling the write tool `book_exchange` with `customer_confirmed=False`. v2 uses the new read-only `check_variant_stock`, and `book_exchange` is only called after an explicit yes. Out-of-scope requests (price match, gift cards, cancellation, address change, wholesale) now get a crisp redirect instead of an order-number prompt or an unrelated store chunk.
3. **Model / Reasoning gap:** none found. The agent is deterministic, so there was no model variance to route.

Quality polish (these cases already passed): empathy and a human option for frustrated refund-status questions (GS-30), per-item returnability on multi-item orders (GS-27), plain size/colour instead of SKUs in exchange confirmations (GS-02, GS-07), and no duplicate apology (GS-21).
