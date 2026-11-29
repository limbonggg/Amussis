"""End-to-end coverage: batch scope -> review cache -> staleness reminder.

The review-staleness nudge is only real if a batch run writes review evidence
and the narrative then reads it. These tests exercise that whole path rather
than hand-building ``review_cache``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from amussis.intelligence.review.batch.scope import (
    collect_reviewed_files_from_batches,
)
from amussis.intelligence.narrative.reminders import compute_reminders
from amussis.intelligence.review.importing.holistic import import_holistic_issues

_STALE_AGE = timedelta(days=30, hours=23)


def _reminder_types(state: dict, *, max_age_days: int = 30) -> set[str]:
    reminders, _ = compute_reminders(
        state,
        "python",
        "middle_grind",
        debt={},
        actions=[],
        dimensions={},
        badge={},
        command="scan",
        config={"review_max_age_days": max_age_days},
    )
    return {reminder["type"] for reminder in reminders}


def _stale_stamp() -> str:
    return (datetime.now(UTC) - _STALE_AGE).isoformat(timespec="seconds")


def test_collector_reports_only_files_the_selected_batches_name() -> None:
    batches = [
        {
            "name": "design_coherence",
            "dimensions": ["design_coherence"],
            "concern_signals": [
                {"file": "./src/a.py"},
                {"file": "src\\b.py"},
                {"file": "./src/a.py"},
            ],
        },
        {
            "name": "naming_quality",
            "dimensions": ["naming_quality"],
            "files_to_read": ["src/c.py", "src/"],
        },
        {
            "name": "type_safety",
            "dimensions": ["type_safety"],
            "files_to_read": ["src/not_selected.py"],
        },
    ]

    reviewed = collect_reviewed_files_from_batches(
        batches=batches,
        selected_indexes=[0, 1],
    )

    assert reviewed == ["src/a.py", "src/b.py", "src/c.py"]


def test_batch_import_populates_file_cache_and_stale_review_fires(
    empty_state, tmp_path: Path
) -> None:
    batches = [
        {
            "name": "design_coherence",
            "dimensions": ["design_coherence"],
            "concern_signals": [{"file": "src/a.py"}, {"file": "src/b.py"}],
        },
    ]
    reviewed = collect_reviewed_files_from_batches(
        batches=batches,
        selected_indexes=[0],
    )
    assert reviewed == ["src/a.py", "src/b.py"]
    stamp = _stale_stamp()

    import_holistic_issues(
        {
            "issues": [],
            "assessments": {"design_coherence": 80},
            "reviewed_files": reviewed,
            "review_scope": {
                "reviewed_files_count": len(reviewed),
                "full_sweep_included": True,
            },
        },
        empty_state,
        "python",
        project_root=tmp_path,
        utc_now_fn=lambda: stamp,
    )

    files = empty_state["review_cache"]["files"]
    assert set(files) == {"src/a.py", "src/b.py"}
    assert {entry["reviewed_at"] for entry in files.values()} == {stamp}
    assert "review_stale" in _reminder_types(empty_state)


def test_holistic_only_import_stamps_review_and_stale_review_fires(
    empty_state, tmp_path: Path
) -> None:
    stamp = _stale_stamp()

    import_holistic_issues(
        {"issues": [], "assessments": {"design_coherence": 80}},
        empty_state,
        "python",
        project_root=tmp_path,
        utc_now_fn=lambda: stamp,
    )

    review_cache = empty_state["review_cache"]
    assert not review_cache.get("files")
    assert review_cache["holistic"]["reviewed_at"] == stamp
    assert "review_stale" in _reminder_types(empty_state)


def test_holistic_review_suppresses_review_not_run_reminder(
    empty_state, tmp_path: Path
) -> None:
    empty_state["strict_score"] = 95.0
    assert "review_not_run" in _reminder_types(empty_state)

    import_holistic_issues(
        {"issues": [], "assessments": {"design_coherence": 80}},
        empty_state,
        "python",
        project_root=tmp_path,
        utc_now_fn=lambda: datetime.now(UTC).isoformat(timespec="seconds"),
    )
    empty_state["strict_score"] = 95.0

    types = _reminder_types(empty_state)
    assert "review_not_run" not in types
    assert "review_stale" not in types
