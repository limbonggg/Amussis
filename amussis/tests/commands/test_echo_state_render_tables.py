"""Stored-state dimension names echoed by the status/scan/next/plan renderers.

``.amussis/state.json`` ships inside the scanned repository, so
``dimension_scores`` keys and ``detectors.subjective_assessment.dimension_key``
are repository-controlled. They must reach the terminal through
``safe_display``, never raw; canonical names must render byte-identically and
every renderer's gating condition must stay exactly as it was.
"""

from __future__ import annotations

import pytest

import amussis.app.commands.next.render as next_render_mod
import amussis.app.commands.plan.queue_render as queue_render_mod
import amussis.app.commands.scan.reporting.dimensions as scan_dimensions_mod
import amussis.app.commands.status.render as status_render_mod
import amussis.app.commands.status.render_dimensions as status_dimensions_mod
from amussis.app.commands.scan.reporting.presentation import dimension_bar
from amussis.base.output.terminal import format_percent_cell, safe_display
from amussis.intelligence.narrative.headline import compute_headline

# ESC [2J (clear screen), a colour code, BEL, a right-to-left override and an
# embedded newline: every class of character the sanitizer must neutralise.
_HOSTILE = "\x1b[2J\x1b[1;31mFAKE\x07\u202e\nx"
_CLEAN = safe_display(_HOSTILE)
_CANONICAL_NAME = "Naming quality"
_CANONICAL_KEY = "naming_quality"


def _identity(text: str, _color: str) -> str:
    """Colourless ``colorize`` so whole lines can be compared literally."""
    return text


def _assert_no_controls(text: str, *, single_line: bool = False) -> None:
    """No ESC/BEL/bidi/non-printable may survive; line breaks are structure."""
    assert "\x1b" not in text
    assert "\x07" not in text
    assert "\u202e" not in text
    if single_line:
        assert "\n" not in text
    for line in text.splitlines():
        assert all(ch.isprintable() for ch in line)


def _subjective_dim_data(name: str, *, checks: int = 10) -> dict:
    """One ``dimension_scores`` entry in the persisted subjective shape."""
    return {
        "score": 72.0,
        "strict": 80.0,
        "failing": 2,
        "checks": checks,
        "detectors": {"subjective_assessment": {"dimension_key": name}},
    }


# ---------------------------------------------------------------------------
# status: render_subjective_dimensions (fixed-width table cell)
# ---------------------------------------------------------------------------

def _status_subjective_row(name: str) -> str:
    bar = dimension_bar(72.0, colorize_fn=_identity, bar_len=5)
    return (
        f"  {name:<22} {'—':>7}  {format_percent_cell(72.0, width=6)}  "
        f"{format_percent_cell(80.0, width=6)}  {bar}  T4  review   [open issues: 0]"
    )


def _render_status_subjective(dim_scores: dict) -> list[dict]:
    state = {"dimension_scores": dim_scores}
    entries = status_dimensions_mod.scorecard_subjective_entries_for_status(
        state, dim_scores
    )
    status_dimensions_mod.render_subjective_dimensions(
        entries, lowest_name=None, bar_len=5, review_issue_counts={}
    )
    return entries


def test_status_subjective_cell_sanitizes_hostile_dimension_name(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(status_dimensions_mod, "colorize", _identity)
    _render_status_subjective({_HOSTILE: _subjective_dim_data(_HOSTILE)})
    out = capsys.readouterr().out

    _assert_no_controls(out)
    # Visible text survives, padded inside the same fixed-width cell.
    assert _status_subjective_row(_CLEAN) in out.splitlines()
    _assert_no_controls(_status_subjective_row(_CLEAN), single_line=True)
    assert _HOSTILE not in out
    assert _CLEAN[:4] in out


def test_status_subjective_cell_renders_canonical_name_identically(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(status_dimensions_mod, "colorize", _identity)
    _render_status_subjective(
        {_CANONICAL_NAME: _subjective_dim_data(_CANONICAL_KEY)}
    )
    out = capsys.readouterr().out

    assert out.splitlines()[-1] == _status_subjective_row(_CANONICAL_NAME)
    # Whole padded cell, not a prefix match: ``:<22`` alignment is preserved.
    assert f"  {_CANONICAL_NAME:<22} " in out


def test_status_subjective_empty_gate_unchanged(capsys) -> None:
    status_dimensions_mod.render_subjective_dimensions(
        [], lowest_name=None, bar_len=5, review_issue_counts={}
    )
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# status: _render_dimension_legend (copy-pasteable --dimensions command)
# ---------------------------------------------------------------------------

def test_status_legend_sanitizes_stale_dimension_key(monkeypatch, capsys) -> None:
    monkeypatch.setattr(status_render_mod, "colorize", _identity)
    entries = [{"dimension_key": _HOSTILE, "stale": True}]
    status_render_mod._render_dimension_legend(entries, objective_backlog=0)
    out = capsys.readouterr().out

    _assert_no_controls(out)
    assert _HOSTILE not in out
    expected = (
        "  1 stale dimension: `amussis review --prepare --dimensions "
        f"{_CLEAN} --force-review-rerun`"
    )
    assert expected in out.splitlines()
    _assert_no_controls(expected, single_line=True)


def test_status_legend_canonical_command_is_byte_identical(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(status_render_mod, "colorize", _identity)
    entries = [{"dimension_key": _CANONICAL_KEY, "stale": True}]
    status_render_mod._render_dimension_legend(entries, objective_backlog=0)
    out = capsys.readouterr().out

    expected = (
        "  1 stale dimension: `amussis review --prepare --dimensions "
        f"{_CANONICAL_KEY} --force-review-rerun`"
    )
    assert out.splitlines()[-1] == expected
    _assert_no_controls(expected, single_line=True)


def test_status_legend_command_keeps_every_name(monkeypatch, capsys) -> None:
    """A rendered command is a flag value: no name may collapse to ``+K more``."""
    monkeypatch.setattr(status_render_mod, "colorize", _identity)
    keys = [
        "naming_quality",
        "logic_clarity",
        "type_safety",
        "design_coherence",
        _HOSTILE,
        "error_consistency",
        "abstraction_fitness",
    ]
    entries = [{"dimension_key": key, "stale": True} for key in keys]
    status_render_mod._render_dimension_legend(entries, objective_backlog=0)
    out = capsys.readouterr().out

    _assert_no_controls(out)
    rendered = ",".join(safe_display(key) for key in keys)
    assert (
        f"  7 stale dimensions: `amussis review --prepare --dimensions "
        f"{rendered} --force-review-rerun`"
    ) in out.splitlines()
    assert "+2 more" not in out
    assert "+K more" not in out


def test_status_legend_backlog_gate_unchanged(monkeypatch, capsys) -> None:
    monkeypatch.setattr(status_render_mod, "colorize", _identity)
    entries = [{"dimension_key": _HOSTILE, "stale": True}]
    status_render_mod._render_dimension_legend(entries, objective_backlog=1900)
    out = capsys.readouterr().out

    assert "[stale] = assessment outdated" in out
    assert "--force-review-rerun" not in out


# ---------------------------------------------------------------------------
# scan: show_scorecard_subjective_measures (row names + stale follow-up)
# ---------------------------------------------------------------------------

def _scan_scorecard_row(name: str) -> str:
    bar = dimension_bar(72.0, colorize_fn=_identity, bar_len=15)
    return (
        "  "
        + f"{name:<18} {bar} {format_percent_cell(72.0)}  "
        + f"(strict {format_percent_cell(80.0)})"
    )


def _scan_skipped_row(name: str) -> str:
    return (
        "  "
        + f"{name:<18} "
        + "─── skipped ───────────────────  (run without --skip-slow)"
    )


def test_scan_scorecard_row_sanitizes_hostile_dimension_name(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(scan_dimensions_mod, "colorize", _identity)
    state = {"dimension_scores": {_HOSTILE: _subjective_dim_data(_HOSTILE)}}
    scan_dimensions_mod.show_scorecard_subjective_measures(state)
    out = capsys.readouterr().out

    _assert_no_controls(out)
    assert _HOSTILE not in out
    assert out.splitlines()[0] == "  Scorecard dimensions (matches scorecard.png):"
    assert out.splitlines()[1] == _scan_scorecard_row(_CLEAN)
    _assert_no_controls(_scan_scorecard_row(_CLEAN), single_line=True)
    assert "FAKE" in out


def test_scan_scorecard_row_renders_canonical_name_identically(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(scan_dimensions_mod, "colorize", _identity)
    state = {
        "dimension_scores": {
            _CANONICAL_NAME: _subjective_dim_data(_CANONICAL_KEY)
        }
    }
    scan_dimensions_mod.show_scorecard_subjective_measures(state)
    out = capsys.readouterr().out

    assert out.splitlines()[1] == _scan_scorecard_row(_CANONICAL_NAME)


def test_scan_scorecard_skipped_row_sanitizes_hostile_name(
    monkeypatch, capsys
) -> None:
    """A not-scanned row prints its name too; it must be sanitised as well."""
    monkeypatch.setattr(scan_dimensions_mod, "colorize", _identity)
    state = {"dimension_scores": {_HOSTILE: {"score": 0.0, "checks": 0}}}
    scan_dimensions_mod.show_scorecard_subjective_measures(state)
    out = capsys.readouterr().out

    _assert_no_controls(out)
    assert out.splitlines()[1] == _scan_skipped_row(_CLEAN)


def test_scan_scorecard_skipped_row_renders_canonical_name_identically(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(scan_dimensions_mod, "colorize", _identity)
    state = {"dimension_scores": {"File health": {"score": 0.0, "checks": 0}}}
    scan_dimensions_mod.show_scorecard_subjective_measures(state)
    out = capsys.readouterr().out

    assert out.splitlines()[1] == _scan_skipped_row("File health")


def test_scan_stale_followup_sanitizes_every_name(monkeypatch, capsys) -> None:
    monkeypatch.setattr(scan_dimensions_mod, "colorize", _identity)
    keys = [
        "naming_quality",
        "logic_clarity",
        "type_safety",
        "design_coherence",
        "abstraction_fitness",
        "error_consistency",
        _HOSTILE,
    ]
    state = {
        "dimension_scores": {
            key: _subjective_dim_data(key) for key in keys
        },
        "subjective_assessments": {
            key: {"needs_review_refresh": True} for key in keys
        },
        "work_items": {},
    }
    scan_dimensions_mod.show_scorecard_subjective_measures(state)
    out = capsys.readouterr().out

    _assert_no_controls(out)
    assert _HOSTILE not in out
    rendered = ",".join(safe_display(key) for key in sorted(keys))
    expected = (
        "  7 stale subjective dimensions — run `amussis review --prepare "
        f"--dimensions {rendered}` then follow your runner's review workflow"
    )
    assert expected in out.splitlines()
    _assert_no_controls(expected, single_line=True)
    assert "+2 more" not in out


def test_scan_stale_followup_canonical_command_byte_identical(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(scan_dimensions_mod, "colorize", _identity)
    state = {
        "dimension_scores": {
            _CANONICAL_KEY: _subjective_dim_data(_CANONICAL_KEY)
        },
        "subjective_assessments": {
            _CANONICAL_KEY: {"needs_review_refresh": True}
        },
        "work_items": {},
    }
    scan_dimensions_mod.show_scorecard_subjective_measures(state)
    out = capsys.readouterr().out

    expected = (
        "  1 stale subjective dimension — run `amussis review --prepare "
        f"--dimensions {_CANONICAL_KEY}` then follow your runner's review workflow"
    )
    assert expected in out.splitlines()
    _assert_no_controls(expected, single_line=True)


def test_scan_stale_followup_open_work_gate_unchanged(monkeypatch, capsys) -> None:
    monkeypatch.setattr(scan_dimensions_mod, "colorize", _identity)
    state = {
        "dimension_scores": {_HOSTILE: _subjective_dim_data(_HOSTILE)},
        "subjective_assessments": {
            _HOSTILE: {"needs_review_refresh": True}
        },
        "work_items": {"review::x": {"status": "open"}},
    }
    scan_dimensions_mod.show_scorecard_subjective_measures(state)
    out = capsys.readouterr().out

    assert _scan_scorecard_row(_CLEAN) in out
    assert "stale subjective dimension" not in out
    assert "--dimensions" not in out


def test_scan_scorecard_empty_gate_unchanged(capsys) -> None:
    scan_dimensions_mod.show_scorecard_subjective_measures({})
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# next: _render_subjective_dimension
# ---------------------------------------------------------------------------

def _next_item(detail: dict) -> dict:
    return {
        "kind": "subjective_dimension",
        "primary_command": "amussis review --prepare",
        "detail": detail,
    }


def test_next_subjective_dimension_sanitizes_name(monkeypatch, capsys) -> None:
    monkeypatch.setattr(next_render_mod, "colorize", _identity)
    next_render_mod._render_subjective_dimension(
        _next_item({"dimension_name": _HOSTILE, "strict_score": 72.0}),
        explain=False,
    )
    out = capsys.readouterr().out

    _assert_no_controls(out)
    assert out.splitlines()[0] == f"  Dimension: {_CLEAN}"
    _assert_no_controls(out.splitlines()[0], single_line=True)
    assert out.splitlines()[1] == "  Score: 72.0%"


def test_next_subjective_dimension_canonical_name_byte_identical(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(next_render_mod, "colorize", _identity)
    next_render_mod._render_subjective_dimension(
        _next_item(
            {"dimension_name": _CANONICAL_NAME, "strict_score": 72.0}
        ),
        explain=False,
    )
    out = capsys.readouterr().out

    assert out.splitlines()[0] == f"  Dimension: {_CANONICAL_NAME}"


def test_next_subjective_dimension_unreadable_score_gate_unchanged(
    monkeypatch, capsys
) -> None:
    """The existing ``n/a`` condition still holds for a sanitised name."""
    monkeypatch.setattr(next_render_mod, "colorize", _identity)
    next_render_mod._render_subjective_dimension(
        _next_item({"dimension_name": _HOSTILE}), explain=False
    )
    out = capsys.readouterr().out

    assert out.splitlines()[0] == f"  Dimension: {_CLEAN}"
    assert out.splitlines()[1] == "  Score: n/a"


# ---------------------------------------------------------------------------
# plan: _build_rows summary column (sanitise before truncation)
# ---------------------------------------------------------------------------

def _queue_item(summary: str) -> dict:
    return {
        "id": "smells::src/x.py::fn",
        "summary": summary,
        "detector": "smells",
        "confidence": "high",
    }


def test_plan_queue_summary_sanitizes_hostile_name() -> None:
    item = _queue_item(f"Fix {_HOSTILE} naming")
    stored = item["summary"]

    rows = queue_render_mod._build_rows([item])
    cell = rows[0][3]

    _assert_no_controls(cell, single_line=True)
    assert cell == f"Fix {_CLEAN} naming"
    assert "FAKE" in cell
    # Rendering must not mutate the stored queue item.
    assert item["summary"] == stored


def test_plan_queue_summary_renders_canonical_text_identically() -> None:
    summary = "Review naming_quality in src/app.py"
    rows = queue_render_mod._build_rows([_queue_item(summary)])

    assert rows == [["1", "high", "smells", summary, ""]]


def test_plan_queue_summary_truncation_never_cuts_an_escape() -> None:
    """An escape can land anywhere near the 48-char cut and must not survive."""
    for pad in range(30, 61):
        item = _queue_item("a" * pad + _HOSTILE + " tail")
        cell = queue_render_mod._build_rows([item])[0][3]

        assert len(cell) == 48  # _truncate remains the length bound
        _assert_no_controls(cell)


def test_plan_queue_rows_empty_gate_unchanged(capsys) -> None:
    assert queue_render_mod._render_queue_rows([], set()) is False
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# narrative headline: stagnation points at the stored dimension name
# ---------------------------------------------------------------------------

def _stagnation_headline(name: str, *, strict_score: float | None = 72.0) -> str | None:
    return compute_headline(
        "stagnation",
        {"lowest_dimensions": [{"name": name, "strict": 72.0}]},
        {},
        None,
        None,
        strict_score,
        strict_score,
        {},
        [{"strict_score": 72.0}] * 3,
    )


def test_headline_stagnation_sanitizes_dimension_name() -> None:
    headline = _stagnation_headline(_HOSTILE)

    assert headline is not None
    _assert_no_controls(headline, single_line=True)
    assert headline == (
        "Score plateaued at 72.0 for 3 scans. "
        f"{_CLEAN} (72.0%) is where the breakthrough is."
    )
    assert "FAKE" in headline


def test_headline_stagnation_canonical_name_byte_identical() -> None:
    assert _stagnation_headline(_CANONICAL_NAME) == (
        "Score plateaued at 72.0 for 3 scans. "
        "Naming quality (72.0%) is where the breakthrough is."
    )


def test_headline_stagnation_requires_strict_score_gate_unchanged() -> None:
    assert _stagnation_headline(_HOSTILE, strict_score=None) is None


@pytest.mark.parametrize(
    "phase, dimensions, debt, expected",
    [
        (
            "middle_grind",
            {"lowest_dimensions": [
                {"name": _HOSTILE, "impact": 2.5, "failing": 3}
            ]},
            {},
            f"{_CLEAN} is your biggest lever: 3 items → +2.5 pts",
        ),
        (
            "middle_grind",
            {"lowest_dimensions": [{"name": _HOSTILE, "strict": 72.0}]},
            {},
            f"5 issues open. {_CLEAN} (72.0%) needs attention "
            "— run `amussis next` to start.",
        ),
        (
            "maintenance",
            {"lowest_dimensions": []},
            {"overall_gap": 7.0, "worst_dimension": _HOSTILE},
            f"Strict 80.0 vs overall 88.0 — 7.0 pts of wontfix debt, "
            f"mostly in {_CLEAN}",
        ),
    ],
)
def test_headline_other_dimension_name_sites_sanitized(
    phase: str, dimensions: dict, debt: dict, expected: str
) -> None:
    headline = compute_headline(
        phase, dimensions, debt, None, None, 80.0, 88.0,
        {"open": 5}, [{"strict_score": 72.0}] * 3,
    )

    assert headline == expected
    assert headline is not None
    _assert_no_controls(headline, single_line=True)
