"""Site copy honesty and server-rendered eval numbers (milestone S1)."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

from web.app import SCENARIOS  # noqa: E402
from web.render_pages import ROUTES, render  # noqa: E402
from web.site_content import (  # noqa: E402
    ADLC_SCORECARD,
    ADLC_STAGES,
    ARCHITECTURE_FLOW,
    GUARDRAILS,
    MODEL_ROUTING,
)
from src.agent.core import ReturnsDeskAgent  # noqa: E402
from src.tools.mock_backend import MockBackend  # noqa: E402

_BANNED = re.compile(
    r"tier1-fast|tier2-frontier|Tier 1|Tier 2|Frontier|Small LLM|Heavy LLM|~60 ms|offline mode",
    re.I,
)

_GOLDEN = json.loads((ROOT / "evals" / "results_v1.json").read_text(encoding="utf-8"))["summary"]
_HELDOUT = json.loads((ROOT / "evals" / "held_out_results.json").read_text(encoding="utf-8"))["summary"]


def _iter_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _iter_strings(v)


class TestSiteContent(unittest.TestCase):
    def test_rendered_eval_numbers_and_no_placeholders(self) -> None:
        for route in ROUTES:
            body = render(route)
            self.assertIsNotNone(body, msg=f"render failed for {route}")
            text = body.decode("utf-8")
            self.assertNotIn("{{", text, msg=f"unfilled placeholder on {route}")

        home = render("/").decode("utf-8")
        proof = render("/proof").decode("utf-8")
        evals = render("/design/evals").decode("utf-8")
        passed = str(_GOLDEN["passed"])
        total = str(_GOLDEN["total"])
        heldout_passed = str(_HELDOUT["passed"])
        heldout_total = str(_HELDOUT["total"])
        for page in (proof, evals):
            self.assertIn(passed, page)
            self.assertIn(total, page)
            self.assertIn(heldout_passed, page)
            self.assertIn(heldout_total, page)
        # Overview is marketing-first; detailed eval numbers live on /proof and /design/evals.
        self.assertNotIn("{{GOLDEN_PASSED}}", home)

    def test_no_banned_marketing_strings_in_site_copy(self) -> None:
        blobs = [
            MODEL_ROUTING,
            GUARDRAILS,
            ARCHITECTURE_FLOW,
            ADLC_STAGES,
            ADLC_SCORECARD,
            SCENARIOS,
        ]
        for blob in blobs:
            for s in _iter_strings(blob):
                self.assertIsNone(_BANNED.search(s), msg=f"banned phrase in site copy: {s!r}")

        for route in ROUTES:
            text = render(route).decode("utf-8")
            m = _BANNED.search(text)
            self.assertIsNone(m, msg=f"banned phrase on rendered {route}: {m.group() if m else ''}")

    def test_router_simulated_labels_on_agent_turn(self) -> None:
        agent = ReturnsDeskAgent(backend=MockBackend(), enable_trace_logging=False)
        session = agent.new_session("site-content-test")
        agent.handle_turn(session, "Hi, I'd like help with a return.")
        router = session.turn_logs[-1]["router"]
        self.assertTrue(router.get("simulated"))
        label = router.get("model_label", "")
        self.assertTrue(label.startswith("simulated-"), msg=label)


if __name__ == "__main__":
    unittest.main()