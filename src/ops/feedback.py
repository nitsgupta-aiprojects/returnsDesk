"""Closed-Loop Feedback Collector & Golden Set Candidate Exporter (Day 5).

Captures:
  1. Explicit signals: thumbs up/down, optional CSAT (1-5), optional comment.
  2. Implicit signals: repeated customer message, rapid escalation request,
     max-turn abandonment, repeated verification friction.
  3. Human-in-the-loop (HITL) escalation tags from support agents.

Exports anonymized, PII-scrubbed Golden Set candidate entries to
logs/feedback_candidates.jsonl so production failures become permanent eval cases.
Pure Python standard library only.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from src.ops.telemetry import PIIScrubber, _APPEND_FILE_LOCK

_HUMAN_REQ_RE = re.compile(
    r"\b(human|real person|speak to (a |an )?(agent|manager|supervisor|person|someone)|"
    r"talk to (a |an )?(agent|manager|person|human)|escalate|transfer me)\b",
    re.I,
)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


class ClosedLoopFeedback:
    """Detects implicit friction and records explicit / HITL feedback."""

    def __init__(self, candidates_path: str | Path | None = None, enabled: bool = True):
        self.enabled = enabled
        self.candidates_path = (
            Path(candidates_path)
            if candidates_path
            else Path(__file__).resolve().parents[2] / "logs" / "feedback_candidates.jsonl"
        )
        self.records: list[dict] = []

    def detect_implicit_signals(
        self,
        session,
        user_text: str,
        turn_log: dict,
        max_turns: int = 6,
    ) -> list[str]:
        signals: list[str] = []
        norm_now = _norm(user_text)

        # 1. Repeated customer message
        prior_user_msgs = [
            _norm(m.get("text", ""))
            for m in (getattr(session, "transcript", [])[:-2])
            if m.get("role") == "user"
        ]
        if norm_now and len(norm_now) >= 6:
            for prev in prior_user_msgs:
                if prev == norm_now:
                    signals.append("repeated_customer_message")
                    break
                # High token overlap (>80%) also indicates repetition
                now_toks = set(norm_now.split())
                prev_toks = set(prev.split())
                if len(now_toks) >= 3 and prev_toks:
                    overlap = len(now_toks & prev_toks) / max(len(now_toks), len(prev_toks))
                    if overlap >= 0.8:
                        signals.append("repeated_customer_message")
                        break

        # 2. Rapid escalation request (within first 2 turns)
        if getattr(session, "turn_count", 0) <= 2 and _HUMAN_REQ_RE.search(user_text or ""):
            signals.append("rapid_escalation_request")

        # 3. Max-turn abandonment
        if turn_log.get("auto_escalation") == "max_turns_reached" or (
            getattr(session, "turn_count", 0) >= max_turns and not getattr(session, "resolved", False)
            and getattr(session, "completed_action", None) is None
            and not getattr(session, "escalated", False)
        ):
            signals.append("max_turn_abandonment")

        # 4. Repeated verification friction
        if getattr(session, "consecutive_failures", 0) >= 2:
            signals.append("repeated_verification_failure")

        return signals

    def record_explicit_feedback(
        self,
        session,
        rating: str,
        csat: int | None = None,
        comment: str = "",
        hitl_tag: str | None = None,
    ) -> dict:
        rating_norm = "up" if str(rating).lower() in ("up", "thumbs_up", "positive", "1", "true") else "down"
        clean_comment, _ = PIIScrubber.scrub_text(comment or "")
        implicit_all: list[str] = []
        for tl in getattr(session, "turn_logs", []):
            for sig in tl.get("implicit_signals", []):
                if sig not in implicit_all:
                    implicit_all.append(sig)

        record = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "conversation_id": session.conversation_id,
            "rating": rating_norm,
            "csat": csat,
            "comment": clean_comment,
            "hitl_tag": hitl_tag,
            "implicit_signals": implicit_all,
            "final_state": session.state,
            "turn_count": session.turn_count,
            "exported_as_candidate": False,
        }

        should_export = (
            rating_norm == "down"
            or (csat is not None and csat <= 3)
            or bool(hitl_tag)
            or bool(implicit_all)
        )
        if should_export:
            candidate = self.export_candidate(
                session,
                trigger_reason=(
                    hitl_tag
                    or ("thumbs_down" if rating_norm == "down" else None)
                    or (f"low_csat_{csat}" if csat is not None and csat <= 3 else None)
                    or ",".join(implicit_all)
                ),
                explicit_record=record,
            )
            record["exported_as_candidate"] = True
            record["candidate_id"] = candidate["candidate_id"]

        self.records.append(record)
        return record

    def export_candidate(self, session, trigger_reason: str, explicit_record: dict | None = None) -> dict:
        user_turns = [
            m.get("text", "") for m in getattr(session, "transcript", []) if m.get("role") == "user"
        ]
        candidate_raw = {
            "candidate_id": f"CAND-{session.conversation_id}-{len(self.records) + 1:03d}",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "status": "pending_strategist_review",
            "trigger_reason": trigger_reason,
            "conversation_id": session.conversation_id,
            "user_turns": user_turns,
            "observed_state": session.state,
            "observed_citations": list(getattr(session, "citations_used", [])),
            "observed_tools": [c.get("tool") for c in getattr(session, "tool_calls_log", [])],
            "explicit_feedback": explicit_record,
            "suggested_bucket": "triage_required",
        }
        scrubbed, _ = PIIScrubber.scrub_obj(candidate_raw)
        if self.enabled:
            self.candidates_path.parent.mkdir(parents=True, exist_ok=True)
            with _APPEND_FILE_LOCK:
                with self.candidates_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(scrubbed, ensure_ascii=False) + "\n")
        return scrubbed
