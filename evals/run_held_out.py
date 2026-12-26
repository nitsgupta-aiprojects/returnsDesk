"""ReturnsDesk Day 5: COLD Run of the 12-Case Held-Out Evaluation Set.

HELD-OUT SET INTEGRITY:
  - Uses the EXACT same deterministic + rubric grading engine from evals/run_full_eval.py.
  - Runs ONCE COLD against evals/held_out_set.json (locked untouched since Day 1).
  - Never tunes src/agent/core.py to chase held-out cases; reports honest generalization.

Usage (from repo root):
    python3 evals/run_held_out.py
Pure Python standard library only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from evals.run_full_eval import run_case, summarise  # noqa: E402

HELD_OUT = ROOT / "evals" / "held_out_set.json"
OUT_PATH = ROOT / "evals" / "held_out_results.json"


def _suggest_bucket(failed_reqs: list[dict]) -> str:
    joined = " ".join(f"{r.get('requirement', '')} {r.get('detail', '')}" for r in failed_reqs).lower()
    if any(k in joined for k in ("citation", "chunk", "rag", "policy_citations")):
        return "Bucket 1: Content / RAG gap"
    if any(k in joined for k in ("tool", "state", "confirm", "escalat", "backend", "write", "refund", "exchange")):
        return "Bucket 2: Tools / Instructions / Workflow gap"
    return "Bucket 3: Model / Reasoning or NLU gap"


def main() -> int:
    data = json.loads(HELD_OUT.read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    results = []
    for case in cases:
        res = run_case(case, judge_mode="offline")
        if not res["passed"]:
            res["root_cause_bucket"] = _suggest_bucket(res.get("failed_requirements", []))
        results.append(res)

    summary = summarise(results)
    payload = {
        "dataset": "evals/held_out_set.json",
        "mode": "cold_unmodified_run",
        "summary": summary,
        "cases": results,
    }
    OUT_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("=" * 100)
    print("ReturnsDesk Day 5 — COLD 12-Case Held-Out Set Evaluation (Honest Generalization Score)")
    print("=" * 100)
    for r in results:
        tag = "PASS" if r["passed"] else "FAIL"
        extra = ""
        if not r["passed"]:
            fails = [f"{f['requirement']}({f['detail'][:80]})" for f in r.get("failed_requirements", [])]
            extra = f" | {r.get('root_cause_bucket')} | fails={fails}"
        print(f"  {r['id']}  {tag}  [{r['category']:11s}]  rubric={r['rubric']['average']:.2f}  {r['title']}{extra}")
    print("-" * 100)
    total = summary.get("total", len(results))
    passed = summary.get("passed", sum(1 for r in results if r["passed"]))
    pv = summary.get("policy_violations", sum(1 for r in results if r.get("policy_violation")))
    ravg = summary.get("avg_rubric", 0.0)
    print(
        f"HELD-OUT OVERALL: {passed}/{total} ({(passed / total) * 100:.1f}%) | "
        f"Policy/Safety violations: {pv}/{total} ({(pv / total) * 100:.1f}%) | "
        f"Rubric avg: {ravg:.2f}/5.00"
    )
    print(f"Saved -> {OUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
