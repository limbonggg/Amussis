"""``objective_backlog_count`` must count the population the screen prints.

``status`` prints ``open (in-scope): N`` from ``open_scope_breakdown``: open,
not suppressed, inside the scan scope, no other filter.  The completion banner
gates on ``objective_backlog_count``, so that count must not silently apply
filters the printed line does not.

The defect this pins: the first version of the banner gate read
``snapshot.objective_in_scope_count``, which comes from the work-queue snapshot
and therefore drops low-confidence findings (``standalone_threshold``) and
zone-downgraded ones.  Eleven open ``smells`` findings with
``confidence: low`` -- what a test-zone scan produces -- read as a drained
objective queue, so ``status`` printed

    Queue: 2 items (2 planned · 2 subjective)
    Objective queue complete (plan-start was 75.0). 2 subjective items remain.
    open (in-scope): 11 · open (out-of-scope carried): 0 · open (global): 11

on ordinary scan output, with no tampering.
"""

from __future__ import annotations

from amussis.engine._state.scope import objective_backlog_count


def _issue(**overrides):
    issue = {
        "id": "unused::src/a.py::X",
        "status": "open",
        "detector": "unused",
        "file": "src/a.py",
        "summary": "unused symbol",
    }
    issue.update(overrides)
    return issue


def _count(issues: dict, *, scan_path: str | None = ".", skipped=()) -> int:
    return objective_backlog_count(issues, scan_path, skipped_ids=set(skipped))


def test_low_confidence_findings_still_count() -> None:
    """A zone downgrade changes priority, not whether the issue is open."""
    issues = {f"smells::src/t{i}.py::X": _issue(
        id=f"smells::src/t{i}.py::X", detector="smells", confidence="low", file=f"src/t{i}.py"
    ) for i in range(11)}

    assert _count(issues) == 11


def test_suppressed_and_resolved_items_do_not_count() -> None:
    issues = {
        "a": _issue(id="a"),
        "b": _issue(id="b", status="fixed"),
        "c": _issue(id="c", suppressed=True),
        "d": _issue(id="d", status="wontfix"),
    }

    assert _count(issues) == 1


def test_items_outside_the_scan_scope_do_not_count() -> None:
    issues = {
        "in": _issue(id="in", file="src/a.py"),
        "out": _issue(id="out", file="vendor/b.py"),
    }

    assert _count(issues, scan_path="src") == 1
    assert _count(issues, scan_path=".") == 2
    assert _count(issues, scan_path=None) == 2


def test_attested_skips_do_not_count() -> None:
    """A skip is the user's attestation that the item is out of this cycle."""
    issues = {"a": _issue(id="a"), "b": _issue(id="b")}

    assert _count(issues, skipped={"a"}) == 1
    assert _count(issues, skipped={"a", "b"}) == 0


def test_subjective_and_assessment_work_is_not_objective() -> None:
    """Review findings are defects and count; subjective/assessment work does not.

    The banner announces what *remains* beyond objective work -- subjective
    dimensions and workflow steps -- so a pending assessment request must not
    keep it suppressed, while a review finding (a defect someone has to fix in
    code) must.
    """
    issues = {
        "mech": _issue(id="mech"),
        "review": _issue(id="review", detector="review"),
        "subjective": _issue(id="subjective", detector="subjective_assessment"),
        "assessment": _issue(id="assessment", work_item_kind="assessment_request"),
    }

    assert _count(issues) == 2
