"""Renderers of persisted scores must show the one displayed value.

``base.rounding.display_score`` is the single display rounding: one decimal,
and a value strictly below 100 can never display as ``100.0``/``100%``. A
renderer that formats the stored float with ``:.1f`` invents the one score that
lies — ``99.96`` prints as "100.0" next to a neighbour (a count, a delta, a
sibling surface using ``format_percent_cell``) that says it is not clean.

Each test below feeds the discriminating value (``99.96`` → displays ``99.9``,
never ``100.0``; ``92.94 → 93.03`` → displays ``92.9 → 93.0``) to one surface
and asserts the reader-visible string, plus a negative control that an
already-rounded ``99.9`` is not re-rounded into a different number.
"""

from __future__ import annotations

from types import SimpleNamespace

from amussis.app.commands.scan.reporting import agent_context as agent_context_mod
from amussis.app.commands.scan.reporting.agent_context import (
    _print_drag_summary,
    _print_score_lines,
    _print_stats_summary,
)
from amussis.app.commands.scan.reporting.presentation import (
    _dimension_delta_entry,
    _render_detector_progress_row,
    _score_recipe_lines,
    show_dimension_deltas,
    show_low_dimension_hints,
    show_score_model_breakdown,
    dimension_bar,
)
from amussis.app.commands.show import dimension_views as dimension_views_mod
from amussis.app.commands.show.dimension_views import _print_dimension_score
from amussis.app.commands.status import cmd as status_cmd_mod
from amussis.app.commands.status import render as status_render
from amussis.base.output.terminal import format_percent_cell
from amussis.base.rounding import display_score
from amussis.engine.planning.render import _plan_dimension_row, _plan_header

_PLAIN = lambda text, _style=None: text  # noqa: E731

DIMENSION = "Code quality"


def _scoring_mod(**overrides):
    """A scoring_mod duck-type for presentation helpers."""
    base = {
        "DIMENSIONS": [SimpleNamespace(name=DIMENSION)],
        "compute_health_breakdown": lambda _ds: {},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _state_with_scores(**scores):
    state = {"stats": {}, "codebase_metrics": {}}
    state.update(scores)
    return state


# ---------------------------------------------------------------------------
# scan/reporting/presentation.py
# ---------------------------------------------------------------------------


def test_pool_average_never_mints_a_perfect_pool():
    """A mechanical pool averaging 99.96 is not a 100.0 pool."""
    lines = _score_recipe_lines(
        mech_frac=0.25, subj_frac=0.75, mech_avg=99.96, subj_avg=0.0
    )
    assert "Pool averages: mechanical 99.9% · subjective 0.0%" in lines
    assert not any("100.0%" in line for line in lines)


def test_pool_average_single_pool_branches_round():
    lines = _score_recipe_lines(
        mech_frac=1.0, subj_frac=0.0, mech_avg=99.96, subj_avg=None
    )
    assert "Mechanical pool average: 99.9%" in lines

    lines = _score_recipe_lines(
        mech_frac=0.0, subj_frac=1.0, mech_avg=None, subj_avg=99.96
    )
    assert "Subjective pool average: 99.9%" in lines


def test_pool_average_keeps_a_real_zero_and_a_real_hundred():
    lines = _score_recipe_lines(
        mech_frac=0.5, subj_frac=0.5, mech_avg=0.0, subj_avg=100.0
    )
    assert "Pool averages: mechanical 0.0% · subjective 100.0%" in lines


def test_dimension_delta_row_moves_on_displayed_values():
    """The gate must be on the displayed pair, not the raw float.

    92.94 → 93.03 is a stored +0.09 that displays as 92.9 → 93.0: a visible
    +0.1 the old ``abs(raw) < 0.1`` gate swallowed. And 99.96 → 99.94 is a
    stored -0.02 that displays as 99.9 → 99.9: a row the old gate would have
    shown only if the raw subtraction passed 0.1, contradicting its endpoints.
    """
    row = _dimension_delta_entry(
        DIMENSION,
        {"score": 92.94, "strict": 92.94},
        {"score": 93.03, "strict": 93.03},
    )
    assert row is not None
    name, old, new, delta, old_s, new_s, s_delta = row
    assert name == DIMENSION
    assert (old, new, delta) == (92.9, 93.0, 0.1)
    assert (old_s, new_s, s_delta) == (92.9, 93.0, 0.1)

    assert (
        _dimension_delta_entry(
            DIMENSION,
            {"score": 99.96, "strict": 99.96},
            {"score": 99.94, "strict": 99.94},
        )
        is None
    )


def test_dimension_delta_row_survives_when_only_strict_moves():
    """A silent health channel does not hide a strict regression."""
    row = _dimension_delta_entry(
        DIMENSION,
        {"score": 99.96, "strict": 90.0},
        {"score": 99.94, "strict": 89.7},
    )
    assert row is not None
    assert row[3] == 0.0  # health displays 99.9 → 99.9
    assert row[6] == -0.3  # strict displays 90.0 → 89.7


def test_show_dimension_deltas_prints_displayed_pair(capsys):
    """The printed endpoints and the printed delta come from one rounding."""
    show_dimension_deltas(
        prev={DIMENSION: {"score": 92.94, "strict": 92.94}},
        current={DIMENSION: {"score": 93.03, "strict": 93.03}},
        scoring_mod=_scoring_mod(),
        colorize_fn=_PLAIN,
    )
    out = capsys.readouterr().out
    assert "Moved:" in out
    assert "92.9% → 93.0%" in out
    assert "(+0.1)" in out
    # No leftover raw-format artifact: endpoints carry the %, the delta does not.
    assert "92.94" not in out and "93.03" not in out


def test_show_dimension_deltas_stays_silent_on_invisible_move(capsys):
    """99.96 → 99.94 displays no change; the section prints nothing."""
    show_dimension_deltas(
        prev={DIMENSION: {"score": 99.96, "strict": 99.96}},
        current={DIMENSION: {"score": 99.94, "strict": 99.94}},
        scoring_mod=_scoring_mod(),
        colorize_fn=_PLAIN,
    )
    assert "Moved:" not in capsys.readouterr().out


def test_weighted_drag_score_cell_rounds_but_estimates_keep_precision(capsys):
    """``score`` is the persisted score; ``pts`` and ``% of pool`` are estimates."""
    scoring_mod = _scoring_mod(
        compute_health_breakdown=lambda _ds: {
            "mechanical_fraction": 1.0,
            "subjective_fraction": 0.0,
            "mechanical_avg": 80.0,
            "subjective_avg": None,
            "entries": [
                {
                    "name": "File health",
                    "score": 99.96,
                    "overall_drag": 1.234,
                    "pool_share": 0.5,
                    "pool": "mechanical",
                }
            ],
        }
    )
    show_score_model_breakdown(
        _state_with_scores(),
        scoring_mod=scoring_mod,
        colorize_fn=_PLAIN,
        dim_scores={"File health": {"score": 99.96}},
    )
    out = capsys.readouterr().out
    assert "(score 99.9%" in out
    assert "score 100.0%" not in out
    assert "-1.23 pts" in out  # point estimate keeps .2f, not floored to 99.9


def test_low_hint_uses_displayed_score_for_gate_and_cell(capsys):
    """A 49.96 displays 50.0 — it is not below the "below 50%" bar it prints."""
    show_low_dimension_hints(
        {DIMENSION: {"score": 49.96, "strict": 49.96}},
        scoring_mod=_scoring_mod(),
        colorize_fn=_PLAIN,
    )
    assert "Needs attention" not in capsys.readouterr().out

    # A displayed 49.9 must not print "(50%)" beside a "below 50%" heading:
    # the cell truncates so the number can only understate, never pass the bar.
    show_low_dimension_hints(
        {DIMENSION: {"score": 49.9, "strict": 49.94}},
        scoring_mod=_scoring_mod(),
        colorize_fn=_PLAIN,
    )
    out = capsys.readouterr().out
    assert f"{DIMENSION} (49%)" in out
    assert "(50%)" not in out


def test_detector_progress_ratio_never_claims_a_perfect_detector(capsys):
    """9997/10000 addressed is 99.9%, not "100% ... 3 open"."""
    row = _render_detector_progress_row(
        "unused", {"total": 10000, "open": 3}, bar_len=15, colorize_fn=_PLAIN
    )
    assert "99.9%" in row
    assert "100%" not in row
    assert "3 open" in row

    row = _render_detector_progress_row(
        "unused", {"total": 10, "open": 0}, bar_len=15, colorize_fn=_PLAIN
    )
    assert "100.0%" in row
    assert "✓" in row


def test_dimension_bar_pictures_the_displayed_score_not_the_raw_float():
    """The bar is a picture of the printed number, not of the raw float.

    A stored 92.96 prints "93.0%" via ``format_percent_cell`` in the cell
    beside the bar; the band check on the raw float failed ``>= 93`` and drew
    a *yellow* bar for a score its own caption calls 93.0 — the picture
    disagreeing with the number it illustrates.
    """
    tagging = lambda text, style=None: f"<{style}>{text}</{style}>"  # noqa: E731

    # A displayed 93.0 gets the stored-93.0 bar: same number, same picture.
    assert dimension_bar(92.96, colorize_fn=tagging) == dimension_bar(
        93.0, colorize_fn=tagging
    )
    assert "yellow" not in dimension_bar(92.96, colorize_fn=tagging)
    assert "green" in dimension_bar(92.96, colorize_fn=tagging)

    # A displayed 92.9 stays yellow — the band does not move for the reader.
    assert "yellow" in dimension_bar(92.94, colorize_fn=tagging)

    # The full-green band too: a stored 97.96 prints 98.0 and must draw the
    # full green bar a stored 98.0 draws. Tagging matters here — HEAD's partial
    # branch appends a second (empty dim) colourise call the fixed ``>= 98``
    # branch does not, and _PLAIN would hide that difference.
    assert dimension_bar(97.96, colorize_fn=tagging) == dimension_bar(
        98.0, colorize_fn=tagging
    )


# ---------------------------------------------------------------------------
# scan/reporting/agent_context.py
# ---------------------------------------------------------------------------


def test_agent_score_lines_never_print_a_fabricated_100(capsys):
    """The agent's only copy of the headline reads like the human one."""
    _print_score_lines(
        overall_score=99.96,
        objective_score=100.0,
        strict_score=99.9,
        verified_strict_score=99.95,
    )
    out = capsys.readouterr().out
    assert "Overall score:   99.9/100" in out
    assert "Objective score: 100.0/100" in out  # a real 100 stays 100
    assert "Strict score:    99.9/100" in out
    assert "Verified score:  99.9/100" in out
    assert "100.0/100" == out.split("Objective score: ")[1].split("\n")[0]


def test_agent_drag_summary_rounds_score_but_not_estimates(
    capsys, monkeypatch
):
    monkeypatch.setattr(
        agent_context_mod,
        "compute_health_breakdown",
        lambda _ds: {
            "entries": [
                {
                    "name": "File health",
                    "score": 99.96,
                    "overall_drag": 1.234,
                    "pool_share": 0.5,
                    "pool": "mechanical",
                }
            ]
        },
    )
    _print_drag_summary({"File health": {"score": 99.96}})
    out = capsys.readouterr().out
    assert "(score 99.9%" in out
    assert "score 100.0%" not in out
    assert "-1.23 pts" in out


def test_agent_strict_gap_derives_from_the_displayed_pair(capsys):
    """The gap must reproduce from the two scores the agent was just shown."""
    state = {
        "stats": {"total": 10, "open": 5, "fixed": 5, "wontfix": 1},
    }
    # 99.96 → 99.80 displays 99.9 / 99.8: the reader computes a 0.1 gap.
    # A raw subtraction reported 0.2, contradicting its own score lines.
    _print_stats_summary(
        state, None, overall_score=99.96, strict_score=99.80
    )
    assert "Strict gap: 0.1 pts" in capsys.readouterr().out

    # A measured 0.0 pair is real data, not the falsy "absent" the old guard
    # treated it as: the gap is a real 0.0, printed like every other gap.
    _print_stats_summary(
        state, None, overall_score=0.0, strict_score=0.0
    )
    assert "Strict gap: 0.0 pts" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# show/dimension_views.py
# ---------------------------------------------------------------------------


def test_show_dimension_score_rounds_and_reads_persisted_input(
    capsys, monkeypatch
):
    monkeypatch.setattr(dimension_views_mod, "colorize", _PLAIN)

    _print_dimension_score(
        {"score": 99.96, "strict": 99.95}, "Code quality"
    )
    out = capsys.readouterr().out
    assert "99.9% health (strict: 99.9%)" in out
    assert "100.0%" not in out

    # An absent strict key falls back to the health score, but an explicit
    # JSON ``null`` is unreadable input: n/a beside a known health score, not
    # a TypeError on ``{None:.1f}``.
    _print_dimension_score({"score": 80.0, "strict": None}, "Code quality")
    out = capsys.readouterr().out
    assert "80.0% health (strict: n/a)" in out


def test_show_dimension_score_reads_numeric_string_and_skips_garbage(
    capsys, monkeypatch
):
    monkeypatch.setattr(dimension_views_mod, "colorize", _PLAIN)

    # A legacy numeric string is a measurement.
    _print_dimension_score({"score": "40", "strict": "40"}, "Code quality")
    assert "40.0% health" in capsys.readouterr().out

    # Garbage and out-of-domain are not scores: no line, no crash, no "500%".
    _print_dimension_score({"score": "abc"}, "Code quality")
    _print_dimension_score({"score": 500.0}, "Code quality")
    _print_dimension_score({}, "Code quality")
    assert "Code quality" not in capsys.readouterr().out


# ---------------------------------------------------------------------------
# engine/planning/render.py
# ---------------------------------------------------------------------------


def test_plan_header_rounds_the_headline_scores():
    header = "\n".join(
        _plan_header(
            {
                "overall_score": 99.96,
                "objective_score": 100.0,
                "strict_score": 99.9,
            },
            {},
        )
    )
    assert "overall 99.9/100" in header
    assert "objective 100.0/100" in header
    assert "strict 99.9/100" in header
    assert "100.0/100" in header  # only the real 100


def test_plan_header_fallback_line_rounds():
    header = "\n".join(_plan_header({"overall_score": 99.96}, {}))
    assert "**Score: 99.9/100**" in header


def test_plan_dimension_row_bolds_on_the_displayed_score():
    # 92.96 displays 93.0: bolding it as below-93 contradicts its own cell.
    row = _plan_dimension_row(
        "File health",
        {"score": 92.96, "strict": 92.96, "checks": 10, "failing": 1},
        tier=1,
        action="fix",
    )
    assert "**" not in row
    assert "93.0%" in row

    row = _plan_dimension_row(
        "File health",
        {"score": 92.94, "strict": 92.94, "checks": 10, "failing": 1},
        tier=1,
        action="fix",
    )
    assert "| **File health** |" in row
    assert "92.9%" in row


# ---------------------------------------------------------------------------
# status/render.py — the focus line
# ---------------------------------------------------------------------------


def _focus_render(capsys, monkeypatch, dim_scores):
    monkeypatch.setattr(status_render, "colorize", _PLAIN)
    monkeypatch.setattr(
        status_render, "_scorecard_subjective_entries", lambda *a: []
    )
    monkeypatch.setattr(
        status_render, "_find_lowest_dimension", lambda ds, _subj: DIMENSION
    )
    monkeypatch.setattr(
        status_render, "_mechanical_focus_impact", lambda **_kw: (0.0, None, None)
    )
    status_render.show_focus_suggestion(dim_scores, {})
    return capsys.readouterr().out


def test_focus_line_never_names_a_dimension_as_100_when_it_is_not(
    capsys, monkeypatch
):
    """99.96 with three open failures is "Focus: X (99.9%)", not "(100.0%)".

    The dimension table the reader just scrolled past formats the same field
    through ``format_percent_cell`` and says 99.9%; the focus line used raw
    ``:.1f`` and claimed the dimension was clean while asking to fix items in
    it — the score disagreeing with its own verb.
    """
    dim_scores = {
        DIMENSION: {
            "score": 99.96,
            "strict": 99.96,
            "failing": 3,
            "strict_failing": 3,
            "detectors": {"unused": {"failing": 3}},
            "strict_detectors": {"unused": {"failing": 3}},
        }
    }
    out = _focus_render(capsys, monkeypatch, dim_scores)
    assert f"Focus: {DIMENSION} (99.9%)" in out
    assert "(100.0%)" not in out
    assert "fix 3 items" in out


def test_focus_line_says_nothing_for_a_true_100(capsys, monkeypatch):
    dim_scores = {
        DIMENSION: {
            "score": 100.0,
            "strict": 100.0,
            "failing": 0,
            "strict_failing": 0,
            "detectors": {},
            "strict_detectors": {},
        }
    }
    out = _focus_render(capsys, monkeypatch, dim_scores)
    assert "Focus:" not in out


# ---------------------------------------------------------------------------
# status/cmd.py — the --by-language row
# ---------------------------------------------------------------------------


def test_by_language_fmt_rounds_the_language_row():
    assert status_cmd_mod._fmt(99.96) == "99.9"
    assert status_cmd_mod._fmt(100.0) == "100.0"
    assert status_cmd_mod._fmt(None) == "n/a"
    assert status_cmd_mod._fmt("abc") == "n/a"


# ---------------------------------------------------------------------------
# Negative control: one display rounding, idempotent, never drifting
# ---------------------------------------------------------------------------


def test_display_rounding_is_idempotent_and_honest_at_boundaries():
    assert display_score(99.96) == 99.9
    assert display_score(display_score(99.96)) == 99.9
    assert display_score(99.9) == 99.9
    assert display_score(100.0) == 100.0
    assert display_score(0.0) == 0.0
    # An already-rounded value re-rendered does not drift.
    assert format_percent_cell(99.9) == format_percent_cell(display_score(99.96))
    assert status_cmd_mod._fmt(99.9) == "99.9"
