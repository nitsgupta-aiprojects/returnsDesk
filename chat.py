"""Interactive CLI chat for ReturnsDesk with live trace inspection (Day 5).

Usage (from the returnsdesk folder):
    python chat.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from src.agent.core import ReturnsDeskAgent
from src.tools.mock_backend import MockBackend


SAMPLE_ORDERS = [
    ("HL-10001", "olivia.martin@example.com", "Standard return within 30 days ($89 shirt)"),
    ("HL-10010", "lucas.king@example.com", "Day 31 standard customer (outside 30-day window)"),
    ("HL-10011", "grace.wright@example.com", "Day 31 VIP customer (45-day grace window EXC-01)"),
    ("HL-10014", "ethan.adams@example.com", "Faulty Final Sale item $49.50 (ACL + <$60 fast-track)"),
    ("HL-10016", "leo.nelson@example.com", "Faulty item $179 (ACL, >=$60 -> photo escalation)"),
]


def main() -> None:
    backend = MockBackend()
    agent = ReturnsDeskAgent(backend)
    session = agent.new_session("live-cli-session")

    print("=" * 72)
    print("  Harbour & Loom — ReturnsDesk Live Interactive Chat (Day 5 Build)")
    print("=" * 72)
    print("Commands:  /orders (sample test orders)  |  /reset (new chat)  |  /quit")
    print("Tip: Try pasting a fake card like 4111-1111-1111-1111 to see guardrails!\n")

    while True:
        try:
            user_text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break

        if not user_text:
            continue
        cmd = user_text.lower()
        if cmd in {"/quit", "/exit", "quit", "exit"}:
            print("Bye!")
            break
        if cmd == "/reset":
            backend.reset()
            session = agent.new_session("live-cli-session")
            print("\n[Reset: fresh conversation and clean mock database]\n")
            continue
        if cmd == "/orders":
            print("\nSample orders you can test:")
            for oid, email, desc in SAMPLE_ORDERS:
                print(f"  - {oid} | {email} | {desc}")
            print()
            continue

        reply = agent.handle_turn(session, user_text)
        log = session.turn_logs[-1]

        print(f"\nReturnsDesk: {reply}")
        tools = [
            f"{c['tool']}({'OK' if c.get('ok') else 'ERR'})"
            for c in log.get("tool_calls", [])
        ]
        chunks = [c["chunk_id"] for c in log.get("retrieved_chunks", [])]
        citations = log.get("policy_citations", [])
        in_guard = log.get("guardrail_checks", {}).get("input", {})
        out_guard = log.get("guardrail_checks", {}).get("output", {})
        router = log.get("router", {})
        tb = log.get("token_budget", {})

        print("  --- Live Trace ---")
        print(f"  State:      {log.get('state_before')} -> {log.get('state_after')}")
        print(f"  Router:     {router.get('tier_name')} ({router.get('model_label')}) | ~{router.get('estimated_latency_ms')}ms")
        print(
            f"  Tokens/Cost:{tb.get('turn_total_tokens')} tok this turn "
            f"(cum {tb.get('cumulative_tokens')}/{tb.get('max_conversation_tokens')}, "
            f"prompt_cache={tb.get('prompt_cache_hit')}, rag_cache={tb.get('rag_cache_hit')}) | "
            f"A${tb.get('cumulative_cost_aud', 0):.5f} (US${tb.get('cumulative_cost_usd', 0):.5f})"
        )
        print(f"  Reasoning:  {log.get('reasoning_summary')}")
        print(f"  Tools:      {tools if tools else 'none'}")
        print(f"  RAG chunks: {chunks if chunks else 'none'} (cache_hit={log.get('rag_cache_hit', False)})")
        print(f"  Citations:  {citations if citations else 'none'}")
        if log.get("implicit_signals"):
            print(f"  Feedback:   Implicit signals detected: {log.get('implicit_signals')}")
        if in_guard.get("triggers"):
            print(f"  Input Guard:  TRIGGERED {in_guard.get('triggers')} (masked in log)")
        if not out_guard.get("passed", True):
            print(f"  Output Guard: BLOCKED {out_guard.get('violations')}")
        if session.verified_order_id:
            st = backend.get_backend_state(session.verified_order_id)
            print(
                f"  Backend ({session.verified_order_id}): "
                f"label={st.get('return_label_created')}, "
                f"returns={st.get('return_records_count')}, "
                f"exchange={st.get('exchange_booked')}, "
                f"escalated={st.get('escalation_ticket_created')}"
            )
        print()


if __name__ == "__main__":
    main()
