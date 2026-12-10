"""Header trust: ``--explain`` and the scope denominator.

The header is the one line an agent reads before acting.  Two P2 defects lived
there: the "N of M" branch returned before the explanation block, so
``--explain`` was silently dropped exactly when the page was truncated; and the
denominator was the *unscoped* plan queue, so a scoped view announced a total
that included items it could not show.
"""

from __future__ import annotations

import argparse

import amussis.app.commands.next.queue_flow as queue_flow_mod
from amussis.base.config import ConfigView
from amussis.engine._plan.schema import empty_plan


def _issue(issue_id: str, *, file: str) -> dict:
    return {
        "id": issue_id,
        "detector": "smells",
        "file": file,
        "summary": issue_id,
        "status": "open",
        "detail": {},
    }


def _args(**overrides) -> argparse.Namespace:
    base = {
        "count": 10,
        "scope": None,
        "status": "open",
        "group": "item",
        "explain": False,
        "cluster": None,
        "include_skipped": False,
        "output": None,
        "format": "terminal",
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _state(*issues: dict) -> dict:
    return {
        "issues": {issue["id"]: issue for issue in issues},
        "work_items": {issue["id"]: issue for issue in issues},
        "dimension_scores": {},
        "scan_path": ".",
        "potentials": {},
        "scan_count": 5,
        "last_scan": "2026-01-01T00:00:00Z",
    }


def _plan(*issues: dict) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [issue["id"] for issue in issues]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"]["postflight_scan_completed_at_scan_count"] = 5
    return plan


def _run(plan: dict, state: dict, **overrides) -> list[dict]:
    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        _args(**overrides),
        state,
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )
    return written


def test_explain_is_rendered_when_the_header_reports_a_truncated_page(capsys) -> None:
    """``next --count 1 --explain`` must print the explanation the payload carries.

    The old header returned from its "N of M" branch, so the very invocation
    that asked for the explanation printed the page without it.
    """
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
        _issue("smells::src/b.py::two", file="src/b.py"),
    ]

    written = _run(_plan(*issues), _state(*issues), count=1, explain=True)

    out = capsys.readouterr().out
    assert "Queue: 1 of 3 items" in out
    assert "Queue context:" in out
    assert "Mode: execute" in out
    assert "queue_explanation" in written[0]


def test_scope_header_does_not_borrow_the_unscoped_denominator(capsys) -> None:
    """A ``--scope`` view with two matches must not say "2 of 3"."""
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
        _issue("smells::src/b.py::two", file="src/b.py"),
    ]

    _run(_plan(*issues), _state(*issues), scope="src/b.py")

    out = capsys.readouterr().out
    assert "Queue: 2 items" in out
    assert "Queue: 2 of 3 items" not in out


def test_scope_header_denominator_is_scoped_before_count_slicing(capsys) -> None:
    """Truncation still says "N of M", but M is the scoped pre-slice total."""
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
        _issue("smells::src/b.py::two", file="src/b.py"),
        _issue("smells::src/b.py::three", file="src/b.py"),
    ]

    _run(_plan(*issues), _state(*issues), scope="src/b.py", count=2)

    out = capsys.readouterr().out
    assert "Queue: 2 of 3 items" in out
    assert "2 of 4" not in out
