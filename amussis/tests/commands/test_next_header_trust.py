"""Header trust: ``--explain`` and the scope denominator.

The header is the one line an agent reads before acting.  Two defects lived
there: the "N of M" branch returned before the explanation block, so
``--explain`` was silently dropped exactly when the page was truncated; and the
denominator was the *unscoped* plan queue, so a scoped view announced a total
that included items it could not show.
"""

from __future__ import annotations

from amussis.tests.commands._next_queue_helpers import (
    make_args as _args,
    make_issue as _issue,
    make_plan as _plan,
    make_state as _state,
    run_queue as _run,
)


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

def test_plain_next_prints_phase_line_without_explain_block(capsys) -> None:
    """Plain ``next`` must carry the Mode context --explain used to hide.

    The phase line is a stdout courtesy only: the JSON payload keeps its
    ``queue_explanation`` exclusively for explicit ``--explain``.
    """
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
    ]

    written = _run(_plan(*issues), _state(*issues))

    out = capsys.readouterr().out
    assert "Phase: execute" in out
    assert "Queue context:" not in out
    assert "queue_explanation" not in written[0]

def test_scoped_plain_next_phase_line_matches_scoped_explain_mode(capsys) -> None:
    """``next --scope`` Phase line must equal ``next --scope --explain`` Mode.

    The plain line used to read the unscoped ctx.snapshot while --explain
    rebuilt a scoped snapshot: a scope matching nothing printed
    "Phase: execute" over the empty view while --explain said "Mode: plan".
    """
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
    ]

    _run(_plan(*issues), _state(*issues), scope="src/zzz")
    plain_out = capsys.readouterr().out

    _run(_plan(*issues), _state(*issues), scope="src/zzz", explain=True)
    explain_out = capsys.readouterr().out

    assert "Phase: plan" in plain_out
    assert "Phase: execute" not in plain_out
    assert "Mode: plan" in explain_out
