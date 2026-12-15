"""Tests for the progression event log."""

from __future__ import annotations

import json
import logging
import os
import stat
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from amussis.engine._state.progression import (
    PROGRESSION_VERSION,
    _queue_summary,
    append_progression_event,
    build_execution_drain_event,
    build_plan_checkpoint_event,
    build_postflight_scan_event,
    build_review_complete_event,
    build_scan_complete_event,
    build_scan_preflight_event,
    build_triage_complete_event,
    last_plan_checkpoint_timestamp,
    load_progression,
    maybe_append_entered_planning,
    maybe_append_execution_drain,
)
from amussis.engine._state.progression_io import _trim_if_needed


@pytest.fixture()
def progression_file(tmp_path: Path) -> Path:
    return tmp_path / "progression.jsonl"


def _mock_state(
    *,
    scan_count: int = 5,
    strict: float = 72.0,
    overall: float = 80.0,
    objective: float = 85.0,
    verified: float = 70.0,
    open_count: int = 3,
) -> dict:
    issues = {f"issue-{i}": {"status": "open"} for i in range(open_count)}
    return {
        "scan_count": scan_count,
        "strict_score": strict,
        "overall_score": overall,
        "objective_score": objective,
        "verified_strict_score": verified,
        "work_items": issues,
        "dimension_scores": {
            "naming": {"score": 80.0, "strict": 75.0},
            "complexity": {"score": 90.0, "strict": 88.0},
        },
        "scan_history": [],
    }


def _mock_plan(*, phase: str = "execute") -> dict:
    return {
        "refresh_state": {"lifecycle_phase": phase},
        "queue_order": [],
        "skipped": {},
        "epic_triage_meta": {},
    }


class TestAppendAndLoad:
    def test_true_append(self, progression_file: Path) -> None:
        """Two events produce 2 lines."""
        e1 = {"event_type": "test1", "schema_version": 1, "payload": {}}
        e2 = {"event_type": "test2", "schema_version": 1, "payload": {}}
        append_progression_event(e1, path=progression_file)
        append_progression_event(e2, path=progression_file)

        events = load_progression(progression_file)
        assert len(events) == 2
        assert events[0]["event_type"] == "test1"
        assert events[1]["event_type"] == "test2"

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
    def test_append_creates_file_owner_only(self, progression_file: Path) -> None:
        """A freshly created progression log must not be group/other accessible or executable."""
        append_progression_event(
            {"event_type": "test1", "schema_version": 1, "payload": {}},
            path=progression_file,
        )
        mode = stat.S_IMODE(os.stat(progression_file).st_mode)
        assert mode == 0o600
        assert mode & 0o077 == 0
        assert mode & 0o111 == 0

    def test_corrupt_line_resilience(
        self, progression_file: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Corrupt lines are skipped with warning; valid lines returned."""
        progression_file.write_text(
            'not valid json\n'
            '{"event_type":"valid","schema_version":1,"payload":{}}\n'
        )
        with caplog.at_level(logging.WARNING):
            events = load_progression(progression_file)
        assert len(events) == 1
        assert events[0]["event_type"] == "valid"
        assert any("corrupt" in r.message for r in caplog.records)

    def test_non_object_lines_are_skipped(
        self, progression_file: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Valid-JSON non-object lines are skipped with a warning."""
        progression_file.write_text(
            '{"event_type":"plan_checkpoint","timestamp":"2026-01-01T00:00:00Z"}\n'
            "null\n"
            "42\n"
            '"x"\n'
            "[]\n"
        )
        with caplog.at_level(logging.WARNING):
            events = load_progression(progression_file)
        assert events == [
            {"event_type": "plan_checkpoint", "timestamp": "2026-01-01T00:00:00Z"}
        ]
        assert any("not a JSON object" in r.message for r in caplog.records)

    def test_last_plan_checkpoint_timestamp_ignores_non_object_lines(
        self, progression_file: Path
    ) -> None:
        """A poison non-object line cannot hide the checkpoint event."""
        progression_file.write_text(
            '{"event_type":"plan_checkpoint","timestamp":"2026-01-01T00:00:00Z"}\n'
            "null\n"
        )
        assert (
            last_plan_checkpoint_timestamp(progression_file)
            == "2026-01-01T00:00:00Z"
        )

    def test_missing_file_returns_empty(self, tmp_path: Path) -> None:
        missing = tmp_path / "nonexistent.jsonl"
        assert load_progression(missing) == []

    def test_last_plan_checkpoint_timestamp_returns_none_for_empty_file(
        self, progression_file: Path
    ) -> None:
        assert last_plan_checkpoint_timestamp(progression_file) is None

    def test_last_plan_checkpoint_timestamp_returns_most_recent_checkpoint(
        self, progression_file: Path
    ) -> None:
        progression_file.write_text(
            "\n".join(
                (
                    json.dumps(
                        {
                            "event_type": "scan_complete",
                            "timestamp": "2026-01-01T00:00:00Z",
                        }
                    ),
                    json.dumps(
                        {
                            "event_type": "plan_checkpoint",
                            "timestamp": "2026-01-02T00:00:00Z",
                        }
                    ),
                    json.dumps(
                        {
                            "event_type": "subjective_review_completed",
                            "timestamp": "2026-01-03T00:00:00Z",
                        }
                    ),
                    json.dumps(
                        {
                            "event_type": "plan_checkpoint",
                            "timestamp": "2026-01-04T00:00:00Z",
                        }
                    ),
                )
            )
            + "\n"
        )

        assert (
            last_plan_checkpoint_timestamp(progression_file)
            == "2026-01-04T00:00:00Z"
        )

    def test_last_plan_checkpoint_timestamp_returns_none_when_absent(
        self, progression_file: Path
    ) -> None:
        progression_file.write_text(
            "\n".join(
                (
                    json.dumps(
                        {
                            "event_type": "scan_complete",
                            "timestamp": "2026-01-01T00:00:00Z",
                        }
                    ),
                    json.dumps(
                        {
                            "event_type": "subjective_review_completed",
                            "timestamp": "2026-01-02T00:00:00Z",
                        }
                    ),
                )
            )
            + "\n"
        )

        assert last_plan_checkpoint_timestamp(progression_file) is None

    def test_torn_tail_is_terminated_before_appending(
        self, progression_file: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A process killed mid-append must not cost the *next* event too.

        The killed process leaves a partial line with no trailing newline.
        Appending straight after it glued the new event onto the fragment, so
        both were unparseable — one interrupted scan silently erased the next
        scan's event. The append now terminates the torn tail first.
        """
        progression_file.write_text('{"event_type":"first","n":1}')

        append_progression_event({"event_type": "second", "n": 2}, path=progression_file)

        assert [e["event_type"] for e in load_progression(progression_file)] == [
            "first",
            "second",
        ]

    def test_torn_multibyte_tail_costs_only_the_torn_line(
        self, progression_file: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A torn multi-byte sequence must not lose the events before it.

        A strict decode raised out of the read loop, so one truncated UTF-8
        character in the last line discarded the entire history — including the
        completed scans that precede it.
        """
        progression_file.write_bytes(
            b'{"event_type":"first","n":1}\n{"event_type":"caf\xc3'
        )

        with caplog.at_level(logging.WARNING):
            events = load_progression(progression_file)

        assert [e["event_type"] for e in events] == ["first"]
        assert any("corrupt" in r.message for r in caplog.records)

    def test_lock_timeout_logs_warning(
        self, progression_file: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Lock acquisition failure logs warning but still appends."""
        event = {"event_type": "test", "schema_version": 1, "payload": {}}
        with (
            patch(
                "amussis.engine._state.progression_io._acquire_lock",
                side_effect=TimeoutError("test timeout"),
            ),
            caplog.at_level(logging.WARNING),
        ):
            append_progression_event(event, path=progression_file)

        assert any("lock" in r.message.lower() for r in caplog.records)
        events = load_progression(progression_file)
        assert len(events) == 1

    def test_append_write_failure_raises(
        self, tmp_path: Path
    ) -> None:
        """A failed append write surfaces OSError instead of vanishing silently.

        Callers wrap the append in ``except Exception`` precisely because a
        failed write is supposed to raise; swallowing it means audit events
        disappear while state and plan mutations persist.
        """
        target_dir = tmp_path / "progression.jsonl"
        target_dir.mkdir()
        event = {"event_type": "test", "schema_version": 1, "payload": {}}

        with pytest.raises(OSError):
            append_progression_event(event, path=target_dir)


class TestTrim:
    def test_trim_enforcement(self, progression_file: Path) -> None:
        """2001 lines trimmed to 2000."""
        lines = [
            json.dumps({"event_type": "e", "n": i}) + "\n"
            for i in range(2001)
        ]
        progression_file.write_text("".join(lines))
        _trim_if_needed(progression_file, max_lines=2000)

        result = load_progression(progression_file)
        assert len(result) == 2000
        assert result[0]["n"] == 1

    def test_no_trim_when_under_limit(self, progression_file: Path) -> None:
        lines = [
            json.dumps({"event_type": "e", "n": i}) + "\n"
            for i in range(100)
        ]
        progression_file.write_text("".join(lines))
        _trim_if_needed(progression_file, max_lines=2000)
        assert len(load_progression(progression_file)) == 100


    def test_trim_holds_lock_across_rewrite(
        self, progression_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The rewrite happens while the advisory lock is held."""
        import amussis.engine._state.progression_io as progression_mod

        lines = [
            json.dumps({"event_type": "e", "n": i}) + "\n" for i in range(2001)
        ]
        progression_file.write_text("".join(lines))

        held: list[bool] = []
        real_acquire = progression_mod._acquire_lock
        real_release = progression_mod._release_lock
        real_write = progression_mod.safe_write_text

        def acquire(fd: int) -> None:
            real_acquire(fd)
            held.append(True)

        def release(fd: int) -> None:
            held.append(False)
            real_release(fd)

        def atomic_write(filepath, content, **kwargs):
            assert held == [True], "rewrite ran without the advisory lock"
            return real_write(filepath, content, **kwargs)

        monkeypatch.setattr(progression_mod, "_acquire_lock", acquire)
        monkeypatch.setattr(progression_mod, "_release_lock", release)
        monkeypatch.setattr(progression_mod, "safe_write_text", atomic_write)

        progression_mod._trim_if_needed(progression_file, max_lines=2000)

        assert held == [True, False]
        assert len(progression_mod.load_progression(progression_file)) == 2000

    def test_trim_failure_preserves_log_and_raises(
        self,
        progression_file: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A failed rewrite surfaces OSError, warns, and leaves the log intact."""
        import amussis.engine._state.progression_io as progression_mod

        lines = [
            json.dumps({"event_type": "e", "n": i}) + "\n" for i in range(2001)
        ]
        progression_file.write_text("".join(lines))

        def boom(filepath, content, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(progression_mod, "safe_write_text", boom)

        with caplog.at_level(logging.WARNING):
            with pytest.raises(OSError, match="disk full"):
                progression_mod._trim_if_needed(progression_file, max_lines=2000)

        assert any("trim failed" in r.message.lower() for r in caplog.records)
        assert len(progression_mod.load_progression(progression_file)) == 2001

    def test_trim_atomic_rewrite_preserves_log_on_rename_failure(
        self, progression_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A kill before the rename leaves the destination byte-identical."""
        import os

        import amussis.engine._state.progression_io as progression_mod

        lines = [
            json.dumps({"event_type": "e", "n": i}) + "\n" for i in range(2001)
        ]
        progression_file.write_text("".join(lines))
        before = progression_file.read_bytes()

        def failing_replace(src, dst):
            raise OSError("kill before rename")

        monkeypatch.setattr(os, "replace", failing_replace)

        with pytest.raises(OSError, match="kill before rename"):
            progression_mod._trim_if_needed(progression_file, max_lines=2000)

        assert progression_file.read_bytes() == before
        assert not list(progression_file.parent.glob("*.tmp"))

    def test_append_logs_trim_failure_without_raising(
        self,
        progression_file: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A trim rewrite failure is maintenance degradation, not a lost event.

        The append already succeeded, so raising would let callers mislabel it
        as an append failure; the trim failure surfaces as its own warning and
        the appended event survives.
        """
        import amussis.engine._state.progression_io as progression_mod

        lines = [
            json.dumps({"event_type": "e", "n": i}) + "\n" for i in range(2001)
        ]
        progression_file.write_text("".join(lines))

        def boom(filepath, content, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(progression_mod, "safe_write_text", boom)

        progression_mod.append_progression_event(
            {"event_type": "e", "scan_count": 50}, path=progression_file
        )

        assert "trim failed after a successful append" in caplog.text.lower()
        assert len(progression_mod.load_progression(progression_file)) == 2002

    def test_trim_waits_for_a_concurrent_lock_holder(
        self, progression_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A concurrent writer holding the lock is never overwritten.

        The trim serializes on the advisory lock: while another writer holds
        it, the trim fails loudly instead of reading and rewriting across that
        writer's append.
        """
        import os
        import threading

        import amussis.engine._state.progression_io as progression_mod

        lines = [
            json.dumps({"event_type": "e", "n": i}) + "\n" for i in range(2001)
        ]
        progression_file.write_text("".join(lines))

        monkeypatch.setattr(progression_mod, "_LOCK_TIMEOUT", 0.2)
        lock_path = progression_file.with_suffix(".jsonl.lock")
        holder_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
        progression_mod._acquire_lock(holder_fd)

        outcome: list[Exception] = []

        def run_trim() -> None:
            try:
                progression_mod._trim_if_needed(progression_file, max_lines=2000)
            except (TimeoutError, OSError) as exc:
                outcome.append(exc)

        thread = threading.Thread(target=run_trim)
        thread.start()
        thread.join(timeout=5)
        progression_mod._release_lock(holder_fd)
        os.close(holder_fd)

        assert not thread.is_alive()
        assert len(outcome) == 1
        assert isinstance(outcome[0], TimeoutError)
        assert len(progression_mod.load_progression(progression_file)) == 2001


class TestBuilders:
    def test_scan_preflight(self) -> None:
        event = build_scan_preflight_event(
            result="blocked",
            reason="5 items remaining",
            queue_count=5,
            phase_before="execute",
            phase_after="execute",
        )
        assert event["event_type"] == "scan_preflight"
        assert event["schema_version"] == PROGRESSION_VERSION
        assert event["payload"]["result"] == "blocked"
        assert event["payload"]["queue_item_count"] == 5
        assert event["phase_before"] == "execute"

    def test_scan_complete(self) -> None:
        state = _mock_state()
        diff = {"new": 3, "auto_resolved": 1, "reopened": 0, "total_current": 10}
        prev_dim_scores = {
            "naming": {"score": 75.0, "strict": 70.0},
            "complexity": {"score": 88.0, "strict": 85.0},
        }
        event = build_scan_complete_event(
            state,
            diff,
            lang="python",
            phase_before="scan",
            phase_after="execute",
            execution_summary={"resolve": 2, "skip": 1},
            prev_dimension_scores=prev_dim_scores,
        )
        assert event["event_type"] == "scan_complete"
        payload = event["payload"]
        assert "scores" not in payload
        assert "prev_scores" not in payload
        assert payload["scan_diff"]["new"] == 3
        assert payload["dimension_scores"]["naming"]["score"] == 80.0
        assert payload["lang"] == "python"
        assert payload["execution_summary"]["resolve"] == 2
        assert payload["dimension_deltas"]["naming"] == 5.0
        assert payload["dimension_deltas"]["complexity"] == 3.0
        assert payload["prev_dimension_scores"] == prev_dim_scores

    def test_postflight_scan(self) -> None:
        event = build_postflight_scan_event(
            scan_count_marker=10,
            phase_before="scan",
            phase_after="plan",
        )
        assert event["event_type"] == "postflight_scan_completed"
        assert event["payload"]["scan_count_marker"] == 10

    def test_review_complete(self) -> None:
        state = _mock_state()
        event = build_review_complete_event(
            state,
            assessment_mode="trusted_internal",
            covered_count=3,
            new_ids_count=2,
            phase_before="review_postflight",
            phase_after="execute",
            covered_dimensions=["naming", "complexity", "error_handling"],
            new_review_ids=["rev-1", "rev-2"],
            dimension_notes_summary={"naming": "Consistent snake_case in api/"},
            review_issue_summaries=[
                {"dimension": "naming", "summary": "Inconsistent naming in utils", "confidence": "high"},
            ],
        )
        assert event["event_type"] == "subjective_review_completed"
        payload = event["payload"]
        assert payload["assessment_mode"] == "trusted_internal"
        assert payload["covered_dimension_count"] == 3
        assert payload["covered_dimensions"] == ["naming", "complexity", "error_handling"]
        assert payload["new_review_ids_count"] == 2
        assert payload["new_review_ids"] == ["rev-1", "rev-2"]
        assert payload["dimension_notes_summary"]["naming"] == "Consistent snake_case in api/"
        assert len(payload["review_issue_summaries"]) == 1
        assert "scores" not in payload
        assert "dimension_scores" in payload

    def test_triage_complete(self) -> None:
        state = _mock_state()
        plan = _mock_plan()
        plan["epic_triage_meta"]["issue_dispositions"] = {
            "id1": {"verdict": "genuine"},
            "id2": {"verdict": "genuine"},
            "id3": {"verdict": "false_positive"},
        }
        plan["skipped"] = {"s1": {}, "s2": {}}
        clusters = {"c1": {"issue_ids": ["id1"]}, "c2": {"issue_ids": ["id2"]}}
        event = build_triage_complete_event(
            plan,
            state,
            completion_mode="manual_triage",
            strategy_summary="Focus on naming first",
            organized=2,
            total=3,
            clusters=clusters,
            phase_before="triage_postflight",
            phase_after="execute",
        )
        assert event["event_type"] == "triage_complete"
        payload = event["payload"]
        assert payload["verdict_counts"]["genuine"] == 2
        assert payload["verdict_counts"]["false_positive"] == 1
        assert payload["cluster_count"] == 2
        assert payload["skip_count"] == 2
        assert "scores" not in payload

    def test_execution_drain(self) -> None:
        state = _mock_state()
        event = build_execution_drain_event(
            state,
            trigger_action="resolve",
            issue_ids=["id1", "id2"],
            cluster_name="naming-fixes",
            phase_before="execute",
            phase_after="execute",
        )
        assert event["event_type"] == "execution_drain"
        payload = event["payload"]
        assert payload["trigger_action"] == "resolve"
        assert payload["issue_ids"] == ["id1", "id2"]
        assert payload["cluster_name"] == "naming-fixes"
        assert "scores" not in payload

    def test_plan_checkpoint(self) -> None:
        state = _mock_state()
        plan = _mock_plan(phase="plan")
        plan["queue_order"] = [
            "issue-1",
            "triage::observe",
            "workflow::create-plan",
            "subjective::naming_quality",
        ]
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 78.0,
            "verified": 69.0,
        }
        plan["previous_plan_start_scores"] = {"strict": 68.0}

        event = build_plan_checkpoint_event(
            state,
            plan,
            phase_before="review_postflight",
            phase_after="plan",
            trigger="subjective_review_cleared",
            source_command="review",
            resolved_since_last=["issue-1", "issue-2"],
            skipped_since_last=["issue-3"],
            execution_summary={"resolve": 2, "skip": 1},
        )

        assert event["event_type"] == "plan_checkpoint"
        payload = event["payload"]
        assert set(payload["scores"]) == {
            "overall",
            "objective",
            "strict",
            "verified_strict",
        }
        assert payload["dimension_scores"]["naming"]["strict"] == 75.0
        assert payload["plan_start_scores"]["strict"] == 70.0
        assert payload["previous_plan_start_scores"]["strict"] == 68.0
        assert payload["open_count"] == 3
        assert payload["queue_summary"] == {
            "objective": 1,
            "triage": 1,
            "workflow": 1,
            "subjective": 1,
        }
        assert payload["trigger"] == "subjective_review_cleared"
        assert event["source_command"] == "review"
        assert "source_command" not in payload
        assert payload["resolved_since_last"] == ["issue-1", "issue-2"]
        assert payload["skipped_since_last"] == ["issue-3"]
        assert payload["execution_summary"] == {"resolve": 2, "skip": 1}

    def test_plan_checkpoint_overrides_take_precedence(self) -> None:
        state = _mock_state()
        plan = _mock_plan()
        plan["plan_start_scores"] = {"strict": 60.0}
        plan["previous_plan_start_scores"] = {"strict": 55.0}

        event = build_plan_checkpoint_event(
            state,
            plan,
            phase_before="scan",
            phase_after="execute",
            trigger="no_subjective_review_needed",
            source_command="scan",
            plan_start_scores_snapshot={"strict": 72.0},
            prev_plan_start_scores_snapshot={"strict": 70.0},
        )

        payload = event["payload"]
        assert payload["plan_start_scores"] == {"strict": 72.0}
        assert payload["previous_plan_start_scores"] == {"strict": 70.0}

    def test_plan_checkpoint_omits_empty_delta_lists_and_defaults_summary(self) -> None:
        state = _mock_state()
        plan = _mock_plan()

        event = build_plan_checkpoint_event(
            state,
            plan,
            phase_before="scan",
            phase_after="execute",
            trigger="no_subjective_review_needed",
            source_command="scan",
            resolved_since_last=[],
            skipped_since_last=None,
            execution_summary=None,
        )

        payload = event["payload"]
        assert "resolved_since_last" not in payload
        assert "skipped_since_last" not in payload
        assert payload["execution_summary"] == {}

    def test_queue_summary_buckets_objective_and_synthetic_items(self) -> None:
        plan = _mock_plan()
        plan["queue_order"] = [
            "unused::dead-import",
            "triage::observe",
            "workflow::create-plan",
            "subjective::naming_quality",
            "strategy::focus",
            "skip-me",
        ]
        plan["skipped"] = {"skip-me": {"issue_id": "skip-me"}}

        assert _queue_summary(plan) == {
            "objective": 1,
            "triage": 1,
            "workflow": 1,
            "subjective": 1,
            "strategy": 1,
        }


class TestConditionalHelpers:
    def test_entered_planning_on_phase_change(
        self, progression_file: Path
    ) -> None:
        """Phase change to planning phase fires exactly one event."""
        state = _mock_state()
        plan = _mock_plan(phase="plan")
        with patch(
            "amussis.engine._state.progression_io.progression_path",
            return_value=progression_file,
        ):
            maybe_append_entered_planning(
                state,
                plan,
                source_command="resolve",
                trigger_action="workflow_resolve",
                issue_ids=["id1"],
                phase_before="execute",
            )
        events = load_progression(progression_file)
        planning_events = [
            e for e in events if e["event_type"] == "entered_planning_mode"
        ]
        assert len(planning_events) == 1

    def test_no_entered_planning_when_same_phase(
        self, progression_file: Path
    ) -> None:
        state = _mock_state()
        plan = _mock_plan(phase="execute")
        with patch(
            "amussis.engine._state.progression_io.progression_path",
            return_value=progression_file,
        ):
            maybe_append_entered_planning(
                state,
                plan,
                source_command="resolve",
                trigger_action="resolve",
                issue_ids=["id1"],
                phase_before="execute",
            )
        events = load_progression(progression_file)
        assert not any(
            e["event_type"] == "entered_planning_mode" for e in events
        )

    def test_execution_drain_on_phase_change(
        self, progression_file: Path
    ) -> None:
        state = _mock_state()
        plan = _mock_plan(phase="plan")
        with patch(
            "amussis.engine._state.progression_io.progression_path",
            return_value=progression_file,
        ):
            maybe_append_execution_drain(
                state,
                plan,
                trigger_action="resolve",
                issue_ids=["id1"],
                phase_before="execute",
            )
        events = load_progression(progression_file)
        drain_events = [
            e for e in events if e["event_type"] == "execution_drain"
        ]
        assert len(drain_events) == 1

    def test_no_execution_drain_when_same_phase(
        self, progression_file: Path
    ) -> None:
        state = _mock_state()
        plan = _mock_plan(phase="execute")
        with patch(
            "amussis.engine._state.progression_io.progression_path",
            return_value=progression_file,
        ):
            maybe_append_execution_drain(
                state,
                plan,
                trigger_action="resolve",
                issue_ids=["id1"],
                phase_before="execute",
            )
        events = load_progression(progression_file)
        assert not any(e["event_type"] == "execution_drain" for e in events)

    def test_scan_without_phase_change_still_records(
        self, progression_file: Path
    ) -> None:
        """scan_complete is unconditional — fires even when phase_before == phase_after."""
        state = _mock_state()
        event = build_scan_complete_event(
            state,
            {"new": 0, "auto_resolved": 0, "reopened": 0, "total_current": 5},
            lang="python",
            phase_before="execute",
            phase_after="execute",
            execution_summary={},
        )
        append_progression_event(event, path=progression_file)
        events = load_progression(progression_file)
        assert len(events) == 1
        assert events[0]["phase_before"] == "execute"
        assert events[0]["phase_after"] == "execute"
        assert events[0]["payload"]["deferred"] is False

    def test_scan_complete_records_deferred_marker(
        self, progression_file: Path
    ) -> None:
        state = _mock_state()
        event = build_scan_complete_event(
            state,
            {"new": 0, "auto_resolved": 0, "reopened": 0, "total_current": 5},
            lang="python",
            phase_before="execute",
            phase_after="execute",
            execution_summary=None,
            deferred=True,
        )
        append_progression_event(event, path=progression_file)
        events = load_progression(progression_file)
        assert events[0]["payload"]["deferred"] is True
