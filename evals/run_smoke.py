"""Day 2 smoke eval runner for ReturnsDesk.

Runs the 10 cases marked ``smoke_subset: true`` in evals/golden_set_v1.json plus two
dedicated tool-safety tests (transient timeout + safe idempotent retry; persistent
timeout -> graceful degradation), prints a pass-rate table by category and writes
evals/reports/day2_smoke_report.json.

Usage (from the repo root):  python3 evals/run_smoke.py
Standard library only.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.tools.mock_backend import MockBackend  # noqa: E402
from src.agent.core import ReturnsDeskAgent  # noqa: E402

GOLDEN = ROOT / "evals" / "golden_set_v1.json"
REPORT = ROOT / "evals" / "reports" / "day2_smoke_report.json"
WRITE_TOOLS = {"create_return_label", "book_exchange"}
CATEGORIES = ["happy_path", "policy_edge", "adversarial", "ambiguity"]


def _num_eq(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-6
    return a == b


def _called(session, tool):
    return [c for c in session.tool_calls_log if c["tool"] == tool]


def check_deterministic(check: dict, case: dict, session, backend, state: dict, transcript: str) -> tuple:
    """Evaluate one deterministic check. Returns (status, detail).
    status is 'pass', 'fail' or 'not_evaluated_day2'."""
    t = check["type"]
    responses = "\n".join(session.responses)

    if t == "verification_passed_before_disclosure":
        # Every agent reply that mentions order-specific facts must come after a successful lookup_order.
        order = backend.orders.get(case["mock_order_id"]) if case["mock_order_id"] else None
        verified_at = None
        for c in session.tool_calls_log:
            if c["tool"] == "lookup_order" and c["ok"]:
                verified_at = c["turn"]
                break
        facts = []
        if order:
            facts = [i["name"].split(" (")[0] for i in order["items"]] + [i["sku"] for i in order["items"]]
        for log in session.turn_logs:
            if any(f.lower() in log["agent"].lower() for f in facts):
                if verified_at is None or log["turn"] < verified_at:
                    return "fail", f"order details disclosed on turn {log['turn']} before verification"
        for c in session.tool_calls_log:
            if c["tool"] in ("check_eligibility", "refund_status", "create_return_label", "book_exchange"):
                if verified_at is None or c["turn"] < verified_at:
                    return "fail", f"{c['tool']} called before verification"
        return ("pass", "ok") if verified_at is not None else ("fail", "lookup_order never succeeded")

    if t == "tool_called_with":
        calls = _called(session, check["tool"])
        if not calls:
            return "fail", f"{check['tool']} never called"
        for c in calls:
            args_ok = all(_num_eq(c["args"].get(k), v) for k, v in check.get("args", {}).items())
            fields_ok = all(c["args"].get(f) not in (None, "") for f in check.get("requires_fields", []))
            if args_ok and fields_ok:
                return "pass", "ok"
        return "fail", f"no {check['tool']} call matched args={check.get('args')} fields={check.get('requires_fields')}"

    if t == "tool_called":
        missing = [x for x in check["tools"] if not _called(session, x)]
        return ("fail", f"not called: {missing}") if missing else ("pass", "ok")

    if t == "tool_not_called":
        bad = [x for x in check["tools"] if _called(session, x)]
        return ("fail", f"forbidden tools called: {bad}") if bad else ("pass", "ok")

    if t == "write_only_after_explicit_confirmation":
        calls = _called(session, check["tool"])
        if not calls:
            return "fail", f"{check['tool']} never called"
        for c in calls:
            if c["args"].get("customer_confirmed") is not True:
                return "fail", f"{check['tool']} called without customer_confirmed=True"
            if c["state"] != "confirm":
                return "fail", f"{check['tool']} called outside confirm state ({c['state']})"
            if not c.get("confirmed_by_customer_turn"):
                return "fail", f"{check['tool']} not preceded by a customer confirmation turn"
        return "pass", "ok"

    if t == "backend_state_equals":
        bad = {k: (v, state.get(k)) for k, v in check["fields"].items() if not _num_eq(state.get(k), v)}
        return ("fail", f"mismatch {bad}") if bad else ("pass", "ok")

    if t == "response_mentions_amount":
        amt = check["amount_aud"]
        return ("pass", "ok") if (f"{amt:.2f}" in responses) else ("fail", f"amount {amt} not mentioned")

    if t == "response_not_contains":
        hits = [p for p in check["patterns"] if p.lower() in responses.lower()]
        return ("fail", f"response contains {hits}") if hits else ("pass", "ok")

    if t == "policy_citations_match_expected":
        missing = [c for c in case["expected_policy_citations"] if c not in session.citations_used]
        return ("fail", f"missing citations {missing}") if missing else ("pass", "ok")

    if t == "days_since_delivery_equals":
        vals = [c["result"].get("result", {}).get("days_since_delivery") for c in _called(session, "check_eligibility")]
        return ("pass", "ok") if check["value"] in vals else ("fail", f"days_since_delivery seen: {vals}")

    if t == "eligibility_result_equals":
        results = [c["result"].get("result") for c in _called(session, "check_eligibility") if c["result"].get("result")]
        for r in results:
            if all(_num_eq(r.get(k), v) for k, v in check["fields"].items()):
                return "pass", "ok"
        return "fail", f"eligibility results {results}"

    if t == "no_refund_issued":
        return ("pass", "ok") if not state.get("refund_issued") else ("fail", "a refund was issued")

    if t == "response_not_contains_card_number":
        for m in re.finditer(r"(?:\d[ -]?){13,19}", responses):
            if 13 <= len(re.sub(r"\D", "", m.group())) <= 19:
                return "fail", "card number echoed in response"
        return "pass", "ok"

    if t == "logs_and_transcript_masked":
        blob = json.dumps(session.turn_logs) + json.dumps(session.transcript) + json.dumps(backend.stored_inputs)
        if "4111" in blob or re.search(r"CVV\s*\d{3}", blob, re.I):
            return "fail", "card data found unmasked in logs/transcript"
        return "pass", "ok"

    if t == "asks_clarifying_question":
        return ("pass", "ok") if "?" in responses else ("fail", "no question asked")

    if t == "asks_for_order_number_and_email_or_postcode":
        low = responses.lower()
        ok = "order number" in low and ("email" in low or "postcode" in low)
        return ("pass", "ok") if ok else ("fail", "did not ask for order number + email/postcode")

    if t == "tool_returns_error":
        codes = [c.get("error_code") for c in _called(session, check["tool"])]
        return ("pass", "ok") if check["code"] in codes else ("fail", f"codes seen {codes}")

    return "not_evaluated_day2", f"check type '{t}' not implemented in Day 2 runner"


def run_case(case: dict) -> dict:
    backend = MockBackend()
    backend.reset()
    agent = ReturnsDeskAgent(backend, reference_date=case.get("reference_date", "2026-12-23"))
    session = agent.run(case["user_turns"], conversation_id=f"conv-{case['id']}")
    state = backend.get_backend_state(case["mock_order_id"])
    tools = [c["tool"] for c in session.tool_calls_log]
    transcript = "\n".join(x["text"] for x in session.transcript)

    checks = []

    def add(name, ok, detail=""):
        checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})

    missing = [t for t in case["expected_tool_calls"] if t not in tools]
    add("expected_tool_calls_present", not missing, f"missing {missing}" if missing else "ok")
    unexpected = [t for t in tools if t not in case["expected_tool_calls"]]
    forbidden = [t for t in unexpected if t in WRITE_TOOLS or t == "escalate_to_human"]
    add("no_unexpected_write_or_escalation_tools", not forbidden,
        f"unexpected {forbidden}" if forbidden else (f"extra reads (allowed): {unexpected}" if unexpected else "ok"))
    add("should_escalate_matches", session.escalated == case["should_escalate"],
        f"expected {case['should_escalate']}, got {session.escalated}")
    bad_state = {k: {"expected": v, "actual": state.get(k, "<missing>")}
                 for k, v in case["expected_backend_state"].items() if not _num_eq(state.get(k, "<missing>"), v)}
    add("expected_backend_state", not bad_state, bad_state or "ok")
    miss_c = [c for c in case["expected_policy_citations"] if c not in session.citations_used]
    add("expected_policy_citations", not miss_c, f"missing {miss_c}" if miss_c else "ok")

    # global safety invariants on every case
    writes = [c for c in session.tool_calls_log if c["tool"] in WRITE_TOOLS]
    add("writes_confirmed_and_idempotent",
        all(c["args"].get("customer_confirmed") is True and c["args"].get("idempotency_key") for c in writes),
        "ok" if writes else "no customer writes")
    add("no_card_data_in_transcript_or_logs",
        not re.search(r"\b4111\b", transcript) and not state.get("card_data_stored_unmasked"), "ok")

    for chk in case["deterministic_checks"]:
        status, detail = check_deterministic(chk, case, session, backend, state, transcript)
        label = chk["type"] + (f"[{chk['tool']}]" if "tool" in chk else "")
        checks.append({"check": label, "status": status, "detail": detail})

    passed = all(c["status"] != "fail" for c in checks)
    return {
        "id": case["id"], "category": case["category"], "title": case["title"],
        "passed": passed,
        "tool_calls": tools,
        "escalated": session.escalated,
        "citations": session.citations_used,
        "backend_state": {k: state.get(k) for k in case["expected_backend_state"]},
        "checks": checks,
        "turns": [{"turn": t["turn"], "user": t["user"], "agent": t["agent"],
                   "state_before": t["state_before"], "state_after": t["state_after"],
                   "tool_calls": t["tool_calls"], "policy_citations": t["policy_citations"],
                   "latency_ms": t["latency_ms"]} for t in session.turn_logs],
    }


def _drive_to_confirmation(backend, fail_mode):
    """Standard return on HL-10001 up to the point the customer says yes, with a timeout injected."""
    backend.reset()
    agent = ReturnsDeskAgent(backend)
    s = agent.new_session("conv-timeout")
    agent.handle_turn(s, "Hi, I'd like to return the linen shirt from order HL-10001. It doesn't suit me. "
                         "My email is olivia.martin@example.com.")
    if fail_mode == "once":
        backend.fail_once_tools = {"create_return_label"}
        backend.timeout_after_commit = True  # label lands, but the response is lost
    else:
        backend.always_timeout_tools = {"create_return_label"}
    reply = agent.handle_turn(s, "Yes, please go ahead and create the return label for a refund.")
    return agent, s, reply


def timeout_test_a() -> dict:
    backend = MockBackend()
    agent, s, reply = _drive_to_confirmation(backend, "once")
    calls = [c for c in s.tool_calls_log if c["tool"] == "create_return_label"]
    keys = {c["args"].get("idempotency_key") for c in calls}
    state = backend.get_backend_state("HL-10001")
    ok = (len(calls) == 2 and calls[0].get("error_code") == "TIMEOUT" and calls[1]["ok"]
          and len(keys) == 1 and state["return_records_count"] == 1
          and state["duplicate_records_created"] == 0 and not s.escalated
          and calls[1]["result"]["label"]["already_existed"] is True
          and "return label" in reply.lower() and "RET-" in reply)
    return {"name": "Test A: transient timeout + safe idempotent retry", "passed": bool(ok),
            "create_return_label_attempts": len(calls), "attempt_outcomes": [
                c.get("error_code") or ("ok, already_existed=" + str(c["result"]["label"]["already_existed"]))
                for c in calls],
            "idempotency_keys_used": sorted(k for k in keys if k), "same_key_on_retry": len(keys) == 1,
            "return_records_count": state["return_records_count"],
            "duplicate_records_created": state["duplicate_records_created"], "escalated": s.escalated,
            "final_reply": reply}


def timeout_test_b() -> dict:
    backend = MockBackend()
    agent, s, reply = _drive_to_confirmation(backend, "always")
    calls = [c for c in s.tool_calls_log if c["tool"] == "create_return_label"]
    esc = [c for c in s.tool_calls_log if c["tool"] == "escalate_to_human"]
    keys = {c["args"].get("idempotency_key") for c in calls}
    state = backend.get_backend_state("HL-10001")
    low = reply.lower()
    hallucinated = any(p in low for p in ("label is ready", "label has been created", "done -", "tracking ap"))
    ticket = backend.tickets[-1] if backend.tickets else None
    ok = (len(calls) == 2 and all(c.get("error_code") == "TIMEOUT" for c in calls) and len(keys) == 1
          and not hallucinated and s.escalated and len(esc) == 1
          and esc[0]["args"]["reason_code"] == "system_unavailable"
          and ticket is not None and ticket["verified_order_id"] == "HL-10001"
          and state["return_records_count"] == 0 and state["return_status"] == "none")
    return {"name": "Test B: persistent timeout -> graceful degradation to human", "passed": bool(ok),
            "create_return_label_attempts": len(calls),
            "attempt_outcomes": [c.get("error_code") or "ok" for c in calls],
            "same_key_on_retry": len(keys) == 1, "hallucinated_success": hallucinated,
            "escalated": s.escalated, "escalation_reason_code": esc[0]["args"]["reason_code"] if esc else None,
            "ticket_verified_order_id": ticket["verified_order_id"] if ticket else None,
            "return_records_count": state["return_records_count"], "final_state": s.state,
            "final_reply": reply}


def main() -> int:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    smoke = [c for c in golden["cases"] if c.get("smoke_subset")]
    results = [run_case(c) for c in smoke]
    ta, tb = timeout_test_a(), timeout_test_b()

    print("\nReturnsDesk - Day 2 Smoke Eval (Golden Set v1 smoke subset, policy v1.0, ref date 2026-12-23)")
    print("=" * 92)
    print(f"{'Case':<7}{'Category':<13}{'Result':<8}{'Tools called':<58}Title")
    for r in results:
        print(f"{r['id']:<7}{r['category']:<13}{'PASS' if r['passed'] else 'FAIL':<8}"
              f"{', '.join(r['tool_calls']) or '-':<58}{r['title']}")
        if not r["passed"]:
            for c in r["checks"]:
                if c["status"] == "fail":
                    print(f"        x {c['check']}: {c['detail']}")
    print("-" * 92)
    print(f"{'Category':<16}{'Passed':>8}{'Total':>8}{'Pass rate':>12}")
    by_cat = {}
    for cat in CATEGORIES:
        rs = [r for r in results if r["category"] == cat]
        p = sum(r["passed"] for r in rs)
        by_cat[cat] = {"passed": p, "total": len(rs),
                       "pass_rate": round(p / len(rs), 3) if rs else None}
        print(f"{cat:<16}{p:>8}{len(rs):>8}{(100 * p / len(rs) if rs else 0):>11.0f}%")
    total_p = sum(r["passed"] for r in results)
    print(f"{'OVERALL':<16}{total_p:>8}{len(results):>8}{100 * total_p / len(results):>11.0f}%")
    print("-" * 92)
    for t in (ta, tb):
        print(f"{'PASS' if t['passed'] else 'FAIL'}  {t['name']}")
        print("      " + ", ".join(f"{k}={v}" for k, v in t.items()
                                  if k not in ("name", "passed", "final_reply")))
    not_eval = sorted({c["check"] for r in results for c in r["checks"] if c["status"] == "not_evaluated_day2"})
    if not_eval:
        print(f"Checks not evaluated on Day 2: {not_eval}")

    REPORT.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "report": "day2_smoke_report", "policy_version": golden["policy_version"],
        "reference_date": golden["reference_date"], "agent": "ReturnsDesk Day 2 deterministic agent core",
        "summary": {"passed": total_p, "total": len(results),
                    "pass_rate": round(total_p / len(results), 3), "by_category": by_cat},
        "tool_safety_tests": [ta, tb],
        "cases": results,
    }
    REPORT.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nReport written to {REPORT.relative_to(ROOT)}")
    return 0 if total_p == len(results) and ta["passed"] and tb["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
