"""Boundary and exactness coverage for the review staleness reminder.

A review that is 30 d 23 h old must not be reported as fresh under a 30-day
threshold. Truncating to whole days made it indistinguishable from exactly
30 days, which the old comparison treated as fresh.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

import amussis.intelligence.narrative.reminders_rules_followup as followup_mod
import amussis.intelligence.narrative.review_staleness as review_staleness_mod
from amussis.base.config import ConfigView


def _state_with_review(age: timedelta, *, holistic: bool = False) -> dict:
    stamp = (datetime.now(UTC) - age).isoformat(timespec="seconds")
    if holistic:
        return {"review_cache": {"holistic": {"reviewed_at": stamp}}}
    return {"review_cache": {"files": {"src/a.py": {"reviewed_at": stamp}}}}


@pytest.mark.parametrize("holistic", [False, True])
def test_30d23h_old_review_is_stale_under_30_day_threshold(holistic: bool) -> None:
    reminders = followup_mod._review_staleness_reminder(
        _state_with_review(timedelta(days=30, hours=23), holistic=holistic),
        ConfigView.from_mapping({"review_max_age_days": 30}),
    )

    assert reminders
    assert reminders[0]["type"] == "review_stale"
    assert "30 days 23 hours" in reminders[0]["message"]


@pytest.mark.parametrize("holistic", [False, True])
def test_29d23h_old_review_is_fresh_under_30_day_threshold(holistic: bool) -> None:
    reminders = followup_mod._review_staleness_reminder(
        _state_with_review(timedelta(days=29, hours=23), holistic=holistic),
        ConfigView.from_mapping({"review_max_age_days": 30}),
    )

    assert reminders == []


def test_newest_review_governs_freshness() -> None:
    now = datetime.now(UTC)
    ancient = (now - timedelta(days=90)).isoformat(timespec="seconds")
    fresh = (now - timedelta(days=1)).isoformat(timespec="seconds")

    stale_holistic_fresh_file = {
        "review_cache": {
            "holistic": {"reviewed_at": ancient},
            "files": {"src/a.py": {"reviewed_at": fresh}},
        }
    }
    fresh_holistic_stale_file = {
        "review_cache": {
            "holistic": {"reviewed_at": fresh},
            "files": {"src/a.py": {"reviewed_at": ancient}},
        }
    }

    assert (
        followup_mod._review_staleness_reminder(
            stale_holistic_fresh_file, ConfigView.from_mapping({"review_max_age_days": 30})
        )
        == []
    )
    assert (
        followup_mod._review_staleness_reminder(
            fresh_holistic_stale_file, ConfigView.from_mapping({"review_max_age_days": 30})
        )
        == []
    )


def test_zero_max_age_disables_staleness() -> None:
    reminders = followup_mod._review_staleness_reminder(
        _state_with_review(timedelta(days=3650)),
        ConfigView.from_mapping({"review_max_age_days": 0}),
    )

    assert reminders == []


def test_naive_timestamp_is_treated_as_utc() -> None:
    stamp = (datetime.now(UTC) - timedelta(days=40)).replace(tzinfo=None)
    state = {"review_cache": {"holistic": {"reviewed_at": stamp.isoformat()}}}

    reminders = followup_mod._review_staleness_reminder(
        state, ConfigView.from_mapping({"review_max_age_days": 30})
    )

    assert reminders
    assert reminders[0]["type"] == "review_stale"


def test_unparseable_timestamp_logs_once_and_does_not_raise(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        review_staleness_mod,
        "log_best_effort_failure",
        lambda _logger, action, _exc: calls.append(action),
    )
    state = {"review_cache": {"files": {"src/a.py": {"reviewed_at": "not-a-date"}}}}

    reminders = followup_mod._review_staleness_reminder(
        state, ConfigView.from_mapping({"review_max_age_days": 1})
    )

    assert reminders == []
    assert len(calls) == 1
