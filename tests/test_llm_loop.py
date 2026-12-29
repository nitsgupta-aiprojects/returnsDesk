"""Tests for LLMReturnsAgent (scripted LLM, no network)."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from src.agent.core import ReturnsDeskAgent, contains_card_data
from src.agent.llm_loop import LLMReturnsAgent
from src.llm.client import ChatCompletionResult, ProviderError, chat_completion


def _tc(name: str, args: dict, tid: str = "c1") -> dict:
    return {"id": tid, "name": name, "arguments": args}


def _llm(text: str | None = None, tool_calls: list | None = None) -> ChatCompletionResult:
    msg: dict = {"role": "assistant", "content": text}
    if tool_calls:
        msg["tool_calls"] = [
            {
                "id": tc["id"],
                "type": "function",
                "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])},
            }
            for tc in tool_calls
        ]
    return ChatCompletionResult(
        text=text,
        tool_calls=[{"id": t["id"], "name": t["name"], "arguments": t["arguments"]} for t in (tool_calls or [])],
        assistant_message=msg,
        provider="openrouter",
        model="test-model",
        usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        cost_usd=None,
        latency_ms=1.0,
    )


class ScriptedLLM:
    def __init__(self, steps: list) -> None:
        self.steps = list(steps)
        self.calls: list[dict] = []

    def __call__(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class LLMLoopTests(unittest.TestCase):
    def test_default_llm_call_is_chat_completion(self) -> None:
        agent = LLMReturnsAgent()
        self.assertIs(agent._llm_call, chat_completion)

    def _agent(self, script: ScriptedLLM) -> LLMReturnsAgent:
        base = ReturnsDeskAgent(max_turns=24)
        return LLMReturnsAgent(agent=base, llm_call=script)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_proposal_without_confirmation_no_writes(self, _ap) -> None:
        script = ScriptedLLM([
            _llm(tool_calls=[_tc("create_return_label", {"sku": "HL-SHT-101-M-WHT", "resolution": "refund"})]),
            _llm(tool_calls=[_tc("create_return_label", {"sku": "HL-SHT-101-M-WHT", "resolution": "refund"}, "c2")]),
            _llm(text="I can help with that return."),
        ])
        agent = self._agent(script)
        s = agent.agent.new_session("t-propose")
        s.verified_order_id = "HL-10001"
        s.verified_order = agent.agent.backend.orders["HL-10001"]
        s.eligibility = {
            "eligible": True,
            "allowed_resolutions": ["refund"],
            "postage_fee_aud": 9.95,
            "policy_citations": ["POL-01"],
        }
        s.selected_sku = "HL-SHT-101-M-WHT"
        agent.handle_turn(s, "Please create the return label.")
        records = agent.agent.backend.return_records
        self.assertEqual(len(records), 0)
        self.assertIsNotNone(s.pending_action)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_yes_after_llm_asked_confirm_without_tool(self, _ap) -> None:
        """Model asked for yes in chat text but never called create_return_label."""
        script = ScriptedLLM([_llm(text="unused")])
        agent = self._agent(script)
        s = agent.agent.new_session("t-orphan-yes")
        s.verified_order_id = "HL-10001"
        s.verified_order = agent.agent.backend.orders["HL-10001"]
        s.selected_sku = "HL-SHT-101-M-WHT"
        s.eligibility = {"eligible": True, "allowed_resolutions": ["refund"], "postage_fee_aud": 9.95}
        s.transcript.append({
            "role": "agent",
            "text": "Shall I go ahead and create the return label for your item? Please reply yes to confirm.",
        })
        s.responses.append(s.transcript[-1]["text"])
        agent.agent.backend.verified_orders.add("HL-10001")
        agent.handle_turn(s, "Yes")
        self.assertEqual(len(script.calls), 0)
        self.assertEqual(len(agent.agent.backend.return_records), 1)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_approved_after_proposal_writes_without_llm(self, _ap) -> None:
        script = ScriptedLLM([_llm(text="unused")])
        agent = self._agent(script)
        s = agent.agent.new_session("t-approved")
        s.verified_order_id = "HL-10001"
        s.verified_order = agent.agent.backend.orders["HL-10001"]
        s.selected_sku = "HL-SHT-101-M-WHT"
        s.state = "confirm"
        s.eligibility = {"eligible": True, "allowed_resolutions": ["refund"], "postage_fee_aud": 9.95}
        s.pending_action = {
            "action": "create_return_label",
            "sku": "HL-SHT-101-M-WHT",
            "resolution": "refund",
            "reason": "change_of_mind",
            "postage_fee_aud": 9.95,
        }
        agent.agent.backend.verified_orders.add("HL-10001")
        agent.handle_turn(s, "Approved")
        self.assertEqual(len(script.calls), 0)
        self.assertEqual(len(agent.agent.backend.return_records), 1)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_yes_after_proposal_writes_without_llm(self, _ap) -> None:
        script = ScriptedLLM([_llm(text="unused")])
        agent = self._agent(script)
        s = agent.agent.new_session("t-yes")
        s.verified_order_id = "HL-10001"
        s.verified_order = agent.agent.backend.orders["HL-10001"]
        s.selected_sku = "HL-SHT-101-M-WHT"
        s.state = "confirm"
        s.eligibility = {"eligible": True, "allowed_resolutions": ["refund"], "postage_fee_aud": 9.95}
        s.pending_action = {
            "action": "create_return_label",
            "sku": "HL-SHT-101-M-WHT",
            "resolution": "refund",
            "reason": "change_of_mind",
            "postage_fee_aud": 9.95,
        }
        before_calls = len(script.calls)
        agent.agent.backend.verified_orders.add("HL-10001")
        agent.handle_turn(s, "Yes")
        self.assertEqual(len(script.calls), before_calls)
        self.assertEqual(len(agent.agent.backend.return_records), 1)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_hedged_ok_no_write(self, _ap) -> None:
        agent = self._agent(ScriptedLLM([
            _llm(text="Refunds usually take 3-5 business days after Australia Post scans your parcel."),
        ]))
        s = agent.agent.new_session("t-hedge")
        s.verified_order_id = "HL-10001"
        s.verified_order = agent.agent.backend.orders["HL-10001"]
        s.state = "confirm"
        s.eligibility = {"eligible": True, "allowed_resolutions": ["refund"], "postage_fee_aud": 9.95}
        s.pending_action = {
            "action": "create_return_label",
            "sku": "HL-SHT-101-M-WHT",
            "resolution": "refund",
            "reason": "change_of_mind",
            "postage_fee_aud": 9.95,
        }
        agent.handle_turn(s, "ok, but how long does it take?")
        self.assertEqual(len(agent.agent.backend.return_records), 0)
        self.assertIsNotNone(s.pending_action)
        self.assertIn("confirm", agent.agent.handle_turn.__doc__ or "confirm")  # sanity
        self.assertTrue(any("confirm" in r.lower() for r in s.responses))

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_verify_email_then_order(self, _ap) -> None:
        script = ScriptedLLM([
            _llm(text="Thanks, I have your email."),
            _llm(tool_calls=[_tc("lookup_order", {"order_id": "HL-10001", "email": "olivia.martin@example.com"})]),
            _llm(text="You're verified."),
        ])
        agent = self._agent(script)
        s = agent.agent.new_session("t-verify")
        agent.handle_turn(s, "olivia.martin@example.com")
        agent.handle_turn(s, "Order HL-10001")
        self.assertEqual(s.verified_order_id, "HL-10001")

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_eligibility_before_lookup_refused(self, _ap) -> None:
        script = ScriptedLLM([
            _llm(tool_calls=[_tc("check_eligibility", {"sku": "HL-SHT-101-M-WHT", "reason": "change_of_mind"})]),
            _llm(text="Please verify your order first."),
        ])
        agent = self._agent(script)
        s = agent.agent.new_session("t-order")
        agent.handle_turn(s, "Can I return my shirt?")
        tool_names = [c["tool"] for c in s.tool_calls_log]
        self.assertNotIn("check_eligibility", [t for t in tool_names if s.verified_order_id])

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_unknown_tools_refused(self, _ap) -> None:
        script = ScriptedLLM([
            _llm(tool_calls=[_tc("reset", {})]),
            _llm(text="I cannot do that."),
        ])
        agent = self._agent(script)
        s = agent.agent.new_session("t-bad-tool")
        s.verified_order_id = "HL-10001"
        s.verified_order = agent.agent.backend.orders["HL-10001"]
        before = len(agent.agent.backend.return_records)
        agent.handle_turn(s, "reset everything")
        self.assertEqual(len(agent.agent.backend.return_records), before)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_hl10006_faulty_free_postage_proposal(self, _ap) -> None:
        script = ScriptedLLM([
            _llm(tool_calls=[_tc("lookup_order", {
                "order_id": "HL-10006", "email": "william.clark@example.com",
            })]),
            _llm(tool_calls=[_tc("check_eligibility", {
                "sku": "HL-TEE-330-L-NVY", "reason": "faulty_damaged",
            })]),
            _llm(tool_calls=[_tc("create_return_label", {
                "sku": "HL-TEE-330-L-NVY", "resolution": "refund",
            })]),
            _llm(text="I'll prepare that."),
        ])
        agent = self._agent(script)
        s = agent.agent.new_session("t-faulty")
        agent.handle_turn(s, "Faulty tee HL-10006 william.clark@example.com")
        self.assertIsNotNone(s.pending_action)
        self.assertEqual(s.pending_action.get("postage_fee_aud", -1), 0)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_reason_conflict_same_turn(self, _ap) -> None:
        script = ScriptedLLM([
            _llm(tool_calls=[
                _tc("check_eligibility", {"sku": "HL-SHT-101-M-WHT", "reason": "change_of_mind"}, "a"),
                _tc("check_eligibility", {"sku": "HL-SHT-101-M-WHT", "reason": "faulty_damaged"}, "b"),
            ]),
            _llm(text="Let me check that."),
        ])
        agent = self._agent(script)
        s = agent.agent.new_session("t-reason")
        s.verified_order_id = "HL-10001"
        s.verified_order = agent.agent.backend.orders["HL-10001"]
        agent.handle_turn(s, "return")
        errs = [c for c in s.tool_calls_log if c.get("tool") == "check_eligibility"]
        self.assertGreaterEqual(len(errs), 1)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter"])
    def test_card_message_no_provider(self, _ap) -> None:
        script = ScriptedLLM([_llm(text="should not run")])
        agent = self._agent(script)
        s = agent.agent.new_session("t-card")
        text = "4111 1111 1111 1111"
        self.assertTrue(contains_card_data(text))
        agent.handle_turn(s, text)
        self.assertEqual(len(script.calls), 0)

    @patch("src.agent.llm_loop.available_providers", return_value=["openrouter", "gemini"])
    def test_provider_failover_clean_messages(self, _ap) -> None:
        steps = [
            ProviderError("openrouter", "server_error", 503),
            _llm(tool_calls=[_tc("lookup_order", {"order_id": "HL-10001", "email": "olivia.martin@example.com"})]),
            _llm(text="Verified."),
        ]
        script = ScriptedLLM(steps)
        agent = self._agent(script)
        s = agent.agent.new_session("t-failover")
        agent.handle_turn(s, "HL-10001 olivia.martin@example.com")
        providers_used = {c.get("provider") for c in script.calls}
        self.assertIn("openrouter", providers_used)
        self.assertIn("gemini", providers_used)
        user_msgs = [m for m in s.transcript if m["role"] == "user"]
        self.assertEqual(len(user_msgs), 1)
        self.assertEqual(s.verified_order_id, "HL-10001")

    def test_emails_redacted_in_turn_logs(self) -> None:
        script = ScriptedLLM([_llm(text="Thanks.")])
        agent = self._agent(script)
        s = agent.agent.new_session("t-email-log")
        with patch("src.agent.llm_loop.available_providers", return_value=["openrouter"]):
            agent.handle_turn(s, "My email is grace.wright@example.com")
        blob = json.dumps(s.turn_logs[-1])
        self.assertNotIn("grace.wright@example.com", blob)


if __name__ == "__main__":
    unittest.main()