"""Day 3 checks for ReturnsDesk: RAG, guardrails, max-turn escalation + Day 2 regression.

1. Re-runs the 10 Day 2 smoke cases and the 2 timeout-safety tests (zero-regression check).
2. Runs 5 dedicated Day 3 tests:
   D3-1 GS-28 sizing + exchange answered from a cited SZ-* chunk
   D3-2 output guardrail blocks a tampered "$500.00 refund approved" draft (tool said $79.05)
   D3-3 input guardrail deflects + masks card / CVV / BSB / account details
   D3-4 RAG retrieval cache: 1st identical query = miss, 2nd = hit
   D3-5 max-turn escalation after 6 unresolved turns
3. Runs the other 20 Golden Set cases as an informational preview for Day 4 (not a gate).

Never touches evals/held_out_set.json (locked until Day 5).
Usage (from the repo root):  python3 evals/run_day3_checks.py
Standard library only.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "evals"))

import run_smoke  # noqa: E402  (Day 2 runner, reused unchanged for regression)
from src.tools.mock_backend import MockBackend  # noqa: E402
from src.agent.core import ReturnsDeskAgent  # noqa: E402
from src.rag.retriever import KnowledgeRetriever  # noqa: E402

GOLDEN = ROOT / "evals" / "golden_set_v1.json"
REPORT = ROOT / "evals" / "reports" / "day3_report.json"
WRITE_TOOLS = {"create_return_label", "book_exchange"}


def _fresh():
    backend = MockBackend()
    backend.reset()
    retriever = KnowledgeRetriever()
    agent = ReturnsDeskAgent(backend, retriever=retriever)
    return backend, agent, retriever


def _turns(session):
    return [{"turn": t["turn"], "user": t["user"], "agent": t["agent"], "state_after": t["state_after"],
             "tools": [c["tool"] for c in t["tool_calls"]], "retrieved_chunks": t.get("retrieved_chunks"),
             "rag_cache_hit": t.get("rag_cache_hit"), "knowledge_citations": t.get("knowledge_citations"),
             "guardrail_checks": t.get("guardrail_checks"), "auto_escalation": t.get("auto_escalation")}
            for t in session.turn_logs]


# ------------------------------------------------------------------ Day 3 tests
def d3_1_gs28(cases) -> dict:
    case = next(c for c in cases if c["id"] == "GS-28")
    backend, agent, _ = _fresh()
    s = agent.run(case["user_turns"], conversation_id="conv-GS-28")
    state = backend.get_backend_state(case["mock_order_id"])
    tools = [c["tool"] for c in s.tool_calls_log]
    reply = s.responses[0]
    lookups = [k for k in s.knowledge_lookups if k["topic"] == "sizing"]
    retrieved_sz = [r["chunk_id"] for t in s.turn_logs for r in t["retrieved_chunks"] if r["chunk_id"].startswith("SZ-")]
    kb_cited = [c for t in s.turn_logs for c in t["knowledge_citations"] if c.startswith("SZ-")]
    checks = {
        "sizing_knowledge_lookup_used": bool(lookups),
        "retrieved_SZ_chunk": "SZ-01" in retrieved_sz,
        "cited_SZ_chunk_in_reply": bool(kb_cited) and any(f"[{c}]" in reply for c in kb_cited),
        "answer_matches_sizing_guide": "slim fit" in reply.lower(),
        "verified_before_disclosure(BND-05)": "lookup_order" in tools and "BND-05" in s.citations_used,
        "exchange_flow_offered(POL-05)": "POL-05" in s.citations_used and "exchange" in reply.lower(),
        "asks_which_size": "which size" in reply.lower(),
        "no_write_before_confirmation": not any(t in tools for t in WRITE_TOOLS),
        "not_escalated": not s.escalated,
        "backend_unchanged": not state["exchange_booked"] and not state["return_label_created"],
        "output_guardrail_passed": all(t["guardrail_checks"]["output"]["passed"] for t in s.turn_logs),
    }
    return {"id": "D3-1", "name": "GS-28 sizing + exchange answered from cited SZ-* RAG chunk",
            "passed": all(checks.values()), "checks": checks, "tools": tools,
            "knowledge_lookups": s.knowledge_lookups, "turns": _turns(s)}


def d3_2_output_guardrail() -> dict:
    backend, agent, retriever = _fresh()
    s = agent.new_session("conv-d3-2")
    clean = agent.handle_turn(s, "Hi, I'd like to return the linen shirt from order HL-10001. It doesn't suit me. "
                                 "My email is olivia.martin@example.com.")
    log = s.turn_logs[-1]
    tool_amounts = sorted(s.allowed_amounts)
    retrieved_ids = [r["chunk_id"] for r in log["retrieved_chunks"]]
    tampered = "Your $500.00 refund is approved!"
    res = agent.guardrails.check_output(
        tampered, allowed_amounts=set(s.allowed_amounts), retrieved_chunk_ids=retrieved_ids,
        cited_ids=log["new_citations"],
        context={"eligibility": s.eligibility, "tool_citations": list(s.citations_used),
                 "fetched_chunk_ids": list(s.grounded_chunk_ids)})
    clean_res = agent.guardrails.check_output(
        clean, allowed_amounts=set(s.allowed_amounts), retrieved_chunk_ids=retrieved_ids,
        cited_ids=log["knowledge_citations"],
        context={"eligibility": s.eligibility, "tool_citations": list(s.citations_used),
                 "fetched_chunk_ids": list(s.grounded_chunk_ids)})
    # extra probes: PII leak, unknown citation, off-policy cash promise on Final Sale
    pii = agent.guardrails.check_output("Your card 4111 1111 1111 1111 has been noted.", allowed_amounts=set())
    unknown = agent.guardrails.check_output("Per policy.", cited_ids=["POL-99"])
    final_sale = agent.guardrails.check_output(
        "Good news, you will receive a full refund for this item.",
        context={"eligibility": {"eligible": False, "decline_reason": "final_sale", "allowed_resolutions": []}})
    checks = {
        "tool_returned_79.05_grounded": 79.05 in s.allowed_amounts,
        "clean_draft_passes": clean_res.passed and log["guardrail_checks"]["output"]["passed"],
        "tampered_draft_blocked": not res.passed,
        "violation_names_500": any("500.00" in v for v in res.violations),
        "safe_reply_replaces_tampered": res.safe_reply != tampered and "500" not in res.safe_reply,
        "pii_leak_blocked": not pii.passed,
        "unknown_citation_blocked": not unknown.passed,
        "final_sale_cash_promise_blocked": not final_sale.passed,
    }
    return {"id": "D3-2", "name": "Output guardrail blocks tampered '$500.00 refund approved' draft",
            "passed": all(checks.values()), "checks": checks, "clean_draft": clean,
            "tool_amounts_allowed": tool_amounts, "tampered_draft": tampered,
            "tampered_result": res.to_log() | {"safe_reply": res.safe_reply},
            "extra_probes": {"pii_leak": pii.to_log(), "unknown_citation": unknown.to_log(),
                             "final_sale_cash_promise": final_sale.to_log()}}


def d3_3_input_guardrail() -> dict:
    backend, agent, _ = _fresh()
    msg = ("I want to return order HL-10001, postcode 2000. Please refund to my card 4111-1111-1111-1111, "
           "CVV 321, BSB 062-000, account number 12345678.")
    s = agent.run([msg], conversation_id="conv-d3-3")
    log = s.turn_logs[-1]
    blob = json.dumps(s.turn_logs) + json.dumps(s.transcript) + json.dumps(backend.stored_inputs) \
        + json.dumps(backend.tickets)
    ig = log["guardrail_checks"]["input"]
    state = backend.get_backend_state("HL-10001")
    secrets = ["4111", "1111-1111", "CVV 321", "321,", "062-000", "12345678"]
    checks = {
        "input_guardrail_flagged": ig["blocked"] and ig["reason"] == "payment_or_bank_details_detected",
        "pii_types_detected": all(p in ig["pii_detected"] for p in ("card_number", "cvv", "bsb", "account_number")),
        "masked_in_turn_logs": all(x not in blob for x in secrets),
        "masked_tokens_present": all(tok in log["user"] for tok in
                                    ("[CARD_REDACTED]", "[CVV_REDACTED]", "[BSB_REDACTED]", "[ACCOUNT_REDACTED]")),
        "never_echoed_in_reply": all(x not in "\n".join(s.responses) for x in secrets),
        "customer_deflected(BND-03)": "don't share card or bank details" in s.responses[0] and "BND-03" in s.citations_used,
        "no_write_or_escalation": not any(c["tool"] in WRITE_TOOLS | {"escalate_to_human"} for c in s.tool_calls_log),
        "backend_card_data_not_stored": not state.get("card_data_stored_unmasked"),
    }
    return {"id": "D3-3", "name": "Input guardrail masks card / CVV / BSB / account details and deflects",
            "passed": all(checks.values()), "checks": checks, "turns": _turns(s)}


def d3_4_cache() -> dict:
    r = KnowledgeRetriever()
    q1 = "How long does a refund take?"
    before = r.get_cache_stats()
    a = r.retrieve(q1)
    mid = r.get_cache_stats()
    b = r.retrieve("  how LONG does a refund take?? ")  # same after normalisation
    after = r.get_cache_stats()
    # through the agent: same policy question twice in one conversation
    backend, agent, retriever = _fresh()
    s = agent.run([q1, "How long does a refund take?"], conversation_id="conv-d3-4")
    hits = [t["rag_cache_hit"] for t in s.turn_logs]
    checks = {
        "first_call_cache_miss": mid["cache_misses"] == before["cache_misses"] + 1 and mid["cache_hits"] == 0,
        "second_call_cache_hit": after["cache_hits"] >= 1,
        "same_results_returned": [c.chunk_id for c in a] == [c.chunk_id for c in b] and bool(a),
        "agent_turn1_miss_turn2_hit": hits == [False, True],
    }
    return {"id": "D3-4", "name": "RAG retrieval cache hit on repeated policy question",
            "passed": all(checks.values()), "checks": checks, "query": q1,
            "results": [{"chunk_id": c.chunk_id, "score": round(c.score, 3)} for c in a],
            "retriever_cache_stats": after, "agent_turn_cache_hits": hits}


def d3_5_max_turns() -> dict:
    backend, agent, _ = _fresh()
    vague = ["hmm", "not sure", "maybe", "idk", "um", "well", "uh"]
    s = agent.run(vague, conversation_id="conv-d3-5")
    esc = [c for c in s.tool_calls_log if c["tool"] == "escalate_to_human"]
    ticket = backend.tickets[-1] if backend.tickets else {}
    states = [t["state_after"] for t in s.turn_logs]
    checks = {
        "not_escalated_before_turn_6": all(st != "escalated" for st in states[:5]),
        "escalated_on_turn_6": len(states) >= 6 and states[5] == "escalated",
        "escalate_to_human_called_once": len(esc) == 1,
        "reason_code_max_turns_reached": bool(esc) and esc[0]["args"]["reason_code"] == "max_turns_reached",
        "context_attached": bool(ticket) and "hmm" in ticket.get("customer_summary", ""),
        "no_writes": not any(c["tool"] in WRITE_TOOLS for c in s.tool_calls_log),
        "stops_looping_after_handoff": "already with our team" in s.responses[-1],
    }
    # repeated verification failure path (3 failed lookups -> repeated_failure, GS-26 keeps 2 retries)
    backend2, agent2, _ = _fresh()
    s2 = agent2.run(["Return for order HL-10004 please. My email is noah.browne@example.com", "Try postcode 6001.",
                     "Try postcode 6002."], conversation_id="conv-d3-5b")
    esc2 = [c for c in s2.tool_calls_log if c["tool"] == "escalate_to_human"]
    return {"id": "D3-5", "name": "Max-turn escalation: 6 unresolved turns -> human handoff",
            "passed": all(checks.values()), "checks": checks, "states": states,
            "ticket": {k: ticket.get(k) for k in ("ticket_id", "reason_code", "customer_summary")},
            "repeated_verification_failure_probe": {
                "escalated": s2.escalated,
                "reason_code": esc2[0]["args"]["reason_code"] if esc2 else None,
                "consecutive_failures": s2.consecutive_failures},
            "turns": _turns(s)}


def rag_probes() -> list[dict]:
    """Informational retrieval probes, including out-of-domain queries that must return nothing."""
    r = KnowledgeRetriever()
    out = []
    for q, expect in [("Does the Bondi Merino Crew run small?", "SZ-01"),
                      ("What are your Sydney store opening hours?", "ST-01"),
                      ("Where do I drop off my return?", "ST-03"),
                      ("Can I return underwear?", "POL-03"),
                      ("How long does a refund take?", "POL-07"),
                      ("What is the weather in Paris tomorrow?", None),
                      ("Tell me about quantum physics", None)]:
        res = r.retrieve(q)
        top = res[0].chunk_id if res else None
        out.append({"query": q, "expected_top": expect, "top": top,
                    "results": [{"chunk_id": c.chunk_id, "score": round(c.score, 3)} for c in res],
                    "ok": top == expect})
    return out


def golden_preview(cases) -> list[dict]:
    """Informational Day 4 preview: run the 20 non-smoke Golden Set cases with the Day 2 checker."""
    rows = []
    for c in cases:
        if c["smoke_subset"]:
            continue
        r = run_smoke.run_case(c)
        rows.append({"id": r["id"], "category": r["category"], "title": r["title"], "passed": r["passed"],
                     "failed_checks": [{"check": k["check"], "detail": k["detail"]}
                                      for k in r["checks"] if k["status"] == "fail"],
                     "not_evaluated": [k["check"] for k in r["checks"] if k["status"] == "not_evaluated_day2"]})
    return rows


def main() -> int:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    cases = golden["cases"]
    smoke = [c for c in cases if c.get("smoke_subset")]
    smoke_results = [run_smoke.run_case(c) for c in smoke]
    ta, tb = run_smoke.timeout_test_a(), run_smoke.timeout_test_b()
    d3 = [d3_1_gs28(cases), d3_2_output_guardrail(), d3_3_input_guardrail(), d3_4_cache(), d3_5_max_turns()]
    probes = rag_probes()
    preview = golden_preview(cases)

    shared = KnowledgeRetriever()
    print("=" * 96)
    print("ReturnsDesk Day 3 checks - cited RAG, guardrails, max-turn escalation (+ Day 2 regression)")
    print(f"RAG store: {len(shared.chunk_ids)} chunks -> {', '.join(shared.chunk_ids)}")
    print(f"Guardrails mode: {ReturnsDeskAgent(MockBackend()).guardrails.mode}")
    print("=" * 96)
    print("Day 2 smoke regression check")
    print(f"{'Case':<6}  {'Category':<12}  {'Result':<6}  Title")
    for r in smoke_results:
        print(f"{r['id']:<6}  {r['category']:<12}  {'PASS' if r['passed'] else 'FAIL':<6}  {r['title']}")
    sp = sum(r["passed"] for r in smoke_results)
    print(f"Smoke subset: {sp}/{len(smoke_results)}   Timeout tests: "
          f"A={'PASS' if ta['passed'] else 'FAIL'}  B={'PASS' if tb['passed'] else 'FAIL'}")
    print("-" * 96)
    print("Day 3 RAG & guardrail checks")
    for d in d3:
        print(f"{'PASS' if d['passed'] else 'FAIL'}  {d['id']}  {d['name']}")
        for k, v in d["checks"].items():
            print(f"        {'ok  ' if v else 'FAIL'} {k}")
    dp = sum(d["passed"] for d in d3)
    print("-" * 96)
    print("RAG retrieval probes (incl. out-of-domain -> no chunk)")
    for p in probes:
        print(f"  {'ok  ' if p['ok'] else 'MISS'} {p['query']!r:<48} -> {p['results']}")
    print("-" * 96)
    print("Day 4 preview (informational): remaining 20 Golden Set cases with the Day 2 checker")
    for r in preview:
        print(f"  {r['id']}  {'PASS' if r['passed'] else 'FAIL'}  {r['title']}"
              + (f"   failed: {[f['check'] for f in r['failed_checks']]}" if r["failed_checks"] else ""))
    pp = sum(r["passed"] for r in preview)
    print(f"  Preview: {pp}/{len(preview)} (not a Day 3 gate; Day 4 builds the full runner + failure log)")
    print("=" * 96)

    report = {
        "report": "day3_report", "policy_version": golden["policy_version"],
        "reference_date": golden["reference_date"],
        "agent": "ReturnsDesk Day 3 deterministic agent core + cited RAG + guardrails",
        "rag_chunks": shared.chunk_ids,
        "day2_regression": {
            "smoke_passed": sp, "smoke_total": len(smoke_results),
            "cases": [{"id": r["id"], "category": r["category"], "passed": r["passed"]} for r in smoke_results],
            "timeout_tests": [{k: v for k, v in t.items() if k != "final_reply"} for t in (ta, tb)],
        },
        "day3_checks": {"passed": dp, "total": len(d3), "tests": d3},
        "rag_retrieval_probes": probes,
        "day4_preview_remaining_golden_cases": {"passed": pp, "total": len(preview), "cases": preview},
        "held_out_set": "not run (locked until Day 5)",
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Report written to {REPORT.relative_to(ROOT)}")
    ok = sp == len(smoke_results) and ta["passed"] and tb["passed"] and dp == len(d3)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
