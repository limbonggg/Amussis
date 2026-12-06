"""`status` must report the measured review age, not the configured threshold.

The line used to print ``config["review_max_age_days"]`` as if it were the age,
so a 7-day threshold claimed a 7-day-old review, and the default threshold hid
the line entirely.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import amussis.app.commands.status.flow as status_flow_mod
from amussis.base.config import ConfigView


def _state_with_review(age: timedelta) -> dict:
    stamp = (datetime.now(UTC) - age).isoformat(timespec="seconds")
    return {"review_cache": {"holistic": {"reviewed_at": stamp}}}


def test_printed_age_is_the_review_age_not_the_threshold(capsys) -> None:
    status_flow_mod._print_review_staleness(
        _state_with_review(timedelta(days=45)),
        ConfigView.from_mapping({"review_max_age_days": 7}),
    )

    out = capsys.readouterr().out
    assert "45 days" in out
    assert "Review staleness: 7 days" not in out
    assert "threshold 7 days" in out


def test_fresh_review_reports_its_own_age(capsys) -> None:
    status_flow_mod._print_review_staleness(
        _state_with_review(timedelta(days=3)),
        ConfigView.from_mapping({"review_max_age_days": 30}),
    )

    out = capsys.readouterr().out
    assert "3 days" in out
    assert "threshold 30 days" in out


def test_oldest_and_newest_are_both_reported_when_they_differ(capsys) -> None:
    now = datetime.now(UTC)
    state = {
        "review_cache": {
            "holistic": {
                "reviewed_at": (now - timedelta(days=2)).isoformat(timespec="seconds")
            },
            "files": {
                "src/old.py": {
                    "reviewed_at": (now - timedelta(days=400)).isoformat(
                        timespec="seconds"
                    )
                },
            },
        }
    }

    status_flow_mod._print_review_staleness(state, ConfigView.from_mapping({"review_max_age_days": 30}))

    out = capsys.readouterr().out
    assert "newest review is 2 days old" in out
    assert "oldest is 400 days old" in out


def test_no_review_on_record_is_stated(capsys) -> None:
    status_flow_mod._print_review_staleness({}, ConfigView.from_mapping({"review_max_age_days": 30}))

    out = capsys.readouterr().out
    assert "no review on record" in out
    assert "threshold 30 days" in out
