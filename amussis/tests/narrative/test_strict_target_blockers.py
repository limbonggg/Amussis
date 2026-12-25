"""A met strict target is not a stop while blockers remain.

The strict score is a saturated per-detector pass rate: a file can gain
hundreds of high-confidence security findings while the displayed number
barely moves. The documented stop gate therefore pairs the score target with
``blocking_open`` -- open, unsuppressed tier-4 or security work items -- so an
agent following the skill never stops with serious findings unresolved.
"""

from __future__ import annotations

from amussis.app.commands.helpers.rendering import format_strict_target_progress
from amussis.intelligence.narrative import signals
from amussis.intelligence.narrative.signals import compute_strict_target


def _item(
    *,
    detector: str = "smells",
    tier: int = 3,
    status: str = "open",
    suppressed: bool = False,
    kind: str = "mechanical_defect",
    origin: str = "scan",
) -> dict:
    return {
        "id": f"{detector}::{tier}::{status}::{suppressed}::{kind}",
        "detector": detector,
        "tier": tier,
        "status": status,
        "suppressed": suppressed,
        "work_item_kind": kind,
        "origin": origin,
    }


def test_target_met_without_blockers_has_no_warning() -> None:
    strict_target = compute_strict_target(90.0, None)

    assert strict_target["state"] == "above"
    assert strict_target["blocking_open"] == 0
    assert strict_target["warning"] is None


def test_on_target_without_blockers_keeps_at_state() -> None:
    strict_target = compute_strict_target(85.0, None)

    assert strict_target["state"] == "at"
    assert strict_target["blocking_open"] == 0
    assert strict_target["warning"] is None


def test_target_met_with_blockers_keeps_state_but_warns() -> None:
    strict_target = compute_strict_target(90.0, None, blocking_open=2)

    # Backwards compatible: the score state still says the target was met.
    assert strict_target["state"] == "above"
    assert strict_target["blocking_open"] == 2
    assert "2 open blockers" in strict_target["warning"]
    assert "resolve" in strict_target["warning"]


def test_single_blocker_warns_in_the_singular() -> None:
    strict_target = compute_strict_target(90.0, None, blocking_open=1)

    assert "1 open blocker remains" in strict_target["warning"]


def test_invalid_config_and_blocker_warnings_are_separate_sentences() -> None:
    strict_target = compute_strict_target(
        90.0, {"target_strict_score": "bad"}, blocking_open=1
    )

    warning = strict_target["warning"]
    assert warning is not None
    assert warning.endswith("resolve before stopping.")
    assert ". Target met, but 1 open blocker remains" in warning


def test_below_target_keeps_its_state_and_exposes_the_count() -> None:
    strict_target = compute_strict_target(70.0, None, blocking_open=1)

    assert strict_target["state"] == "below"
    assert strict_target["blocking_open"] == 1
    assert strict_target["warning"] is None


def test_count_blocking_open_counts_security_and_tier_four_only() -> None:
    issues = {
        "security::a.py::sqli": _item(detector="security", tier=2),
        "smells::b.py::long": _item(detector="smells", tier=4),
        "smells::c.py::style": _item(detector="smells", tier=3),
        "unused::d.py::import": _item(detector="unused", tier=1),
    }

    assert signals.count_blocking_open(issues) == 2


def test_count_blocking_open_skips_suppressed_resolved_and_synthetic() -> None:
    issues = {
        "security::a.py::suppressed": _item(
            detector="security", tier=2, suppressed=True
        ),
        "security::b.py::wontfix": _item(
            detector="security", tier=2, status="wontfix"
        ),
        "subjective_review::c.py::assess": _item(
            detector="subjective_review",
            tier=4,
            kind="assessment_request",
            origin="synthetic_task",
        ),
        "triage::d.py::task": _item(
            detector="smells",
            tier=4,
            kind="mechanical_defect",
            origin="synthetic_task",
        ),
        "security::e.py::real": _item(detector="security", tier=2),
    }

    assert signals.count_blocking_open(issues) == 1


def test_count_blocking_open_skips_scoring_excluded_detectors() -> None:
    """A zero-weight detector never blocks: it cannot lower the target score.

    ``clippy_pedantic`` is tier 4 but scoring-excluded, so counting it made
    the documented stop rule unsatisfiable on every Rust project.
    """
    issues = {
        "clippy_pedantic::a.py::style": _item(detector="clippy_pedantic", tier=4),
    }

    assert signals.count_blocking_open(issues) == 0


def test_count_blocking_open_counts_real_security_beside_excluded_detector() -> None:
    issues = {
        "clippy_pedantic::a.py::style": _item(detector="clippy_pedantic", tier=4),
        "security::b.py::sqli": _item(detector="security", tier=2),
    }

    assert signals.count_blocking_open(issues) == 1


def test_rendering_shows_blockers_beside_a_met_target() -> None:
    lines, target, gap = format_strict_target_progress(
        {
            "target": 85.0,
            "current": 90.0,
            "gap": -5.0,
            "state": "above",
            "blocking_open": 2,
            "warning": None,
        }
    )

    assert target == 85.0
    assert gap == -5.0
    blocker_lines = [text for text, _style in lines if "2 blockers" in text]
    assert blocker_lines
    assert "tier 4" in blocker_lines[0] or "security" in blocker_lines[0]
    assert not any("on target" in text or "above target" in text for text, _ in lines)
    target_lines = [style for text, style in lines if "Strict target:" in text]
    assert target_lines == ["yellow"]


def test_rendering_does_not_repeat_the_blocker_warning() -> None:
    warning = "Target met, but 2 open blockers remain; resolve before stopping"
    lines, _target, _gap = format_strict_target_progress(
        {
            "target": 85.0,
            "current": 90.0,
            "gap": -5.0,
            "state": "above",
            "blocking_open": 2,
            "warning": warning,
        }
    )

    texts = [text for text, _style in lines]
    assert texts.count(f"  * {warning}") == 1
    assert sum("blocker" in text for text in texts) == 1


def test_rendering_keeps_blocker_line_beside_an_unrelated_warning() -> None:
    lines, _target, _gap = format_strict_target_progress(
        {
            "target": 85.0,
            "current": 90.0,
            "gap": -5.0,
            "state": "above",
            "blocking_open": 1,
            "warning": "Invalid config `target_strict_score='x'`; using 95.",
        }
    )

    texts = [text for text, _style in lines]
    assert any("Invalid config" in text for text in texts)
    assert any("1 blocker still open" in text for text in texts)


def test_next_narrative_threads_blockers_into_strict_target() -> None:
    from amussis.intelligence.narrative.core import (
        NarrativeContext,
        compute_narrative,
    )
    from amussis.state import empty_state

    state = empty_state()
    state["work_items"] = {
        item["id"]: item
        for item in (
            _item(detector="security", tier=3),
            _item(tier=4),
            _item(tier=3),
        )
    }

    narrative = compute_narrative(state, NarrativeContext(command="status"))

    assert narrative["strict_target"]["blocking_open"] == 2


def test_blocking_open_ids_are_shared_with_count() -> None:
    issues = {
        "security::a.py::sqli": _item(detector="security", tier=2),
        "smells::b.py::eval": _item(tier=4),
        "security::c.py::suppressed": _item(
            detector="security", tier=2, suppressed=True
        ),
        "smells::d.py::closed": _item(tier=4, status="fixed"),
        "subjective_review::e.py::assess": _item(
            detector="subjective_review",
            tier=4,
            kind="assessment_request",
            origin="synthetic_task",
        ),
        "triage::f.py::task": _item(tier=4, origin="synthetic_task"),
        "clippy_pedantic::g.py::style": _item(
            detector="clippy_pedantic", tier=4
        ),
        "smells::h.py::style": _item(tier=3),
    }
    expected = {"security::a.py::sqli", "smells::b.py::eval"}

    assert signals.blocking_open_ids(issues) == expected
    assert signals.count_blocking_open(issues) == len(expected)
