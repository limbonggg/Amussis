"""A loadable state file must never crash a read-only command.

``dimension_scores`` is persisted input: the loader does not type-check it, so
any JSON value can reach the readers. ``data.get("detectors", {})`` only covers
an *absent* key — a JSON ``null`` passes through and the next ``in``/``.get``
raises, which took down the whole ``status`` command:

    File "amussis/engine/planning/scorecard_dimensions.py", line 66
    TypeError: argument of type 'NoneType' is not a container or iterable

Every site below feeds a null payload (or a wrong-typed one) and asserts the
surface completes with a documented degraded answer: a malformed value reads as
*absent*, never as a fabricated confident value and never as a zero score.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.next.render_scoring as render_scoring_mod
from amussis.app.commands.next.subjective import _low_subjective_dimensions
from amussis.app.commands.scan.reporting.agent_context import (
    _print_dimension_table,
    _split_dimension_scores,
)
from amussis.app.commands.scan.reporting.dimensions import (
    _count_or_none,
    scorecard_dimension_entries,
    show_low_dimension_hints,
    show_score_model_breakdown,
)
from amussis.app.commands.scan.reporting.subjective import subjective_rerun_command
from amussis.base.coercions import coerce_count
from amussis.base.output.terminal import format_count_cell
from amussis.engine._plan.triage.strategist_data import (
    completed_cluster_summary_from_progression,
    rework_loop_detection,
)
from amussis.engine._plan.triage.prompt import _append_dimension_scores_section
from amussis.engine._scoring.state_integration import _update_objective_health
from amussis.engine._scoring.subjective.core import _compute_dimension_score
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
)
from amussis.engine._work_queue.synthetic import build_subjective_items
from amussis.app.commands.scan.reporting.presentation import (
    _dimension_delta_entry,
    _score_recipe_lines,
)
from amussis.app.commands.show.scope import resolve_entity
from amussis.app.commands.status import render as status_render
from amussis.app.commands.status.render_dimensions import (
    find_lowest_dimension,
    render_objective_dimensions,
)
from amussis.engine._scoring.detection import merge_potentials
from amussis.engine._state.merge_history import (
    _scan_score_snapshot,
    _subjective_integrity_snapshot,
)
from amussis.engine._state.progression import _dimensions_snapshot
from amussis.engine._state.progression import build_scan_complete_event
from amussis.engine._state.scoring import suppression_metrics
from amussis.base.output.terminal import format_percent_cell, format_score_delta
from amussis.base.rounding import display_delta
from amussis.engine._scoring.results.health import (
    _dimension_checks,
    compute_health_breakdown,
    compute_health_score,
)
from amussis.engine._scoring.results.impact import compute_score_impact
from amussis.app.commands.next.render_scoring import render_dimension_context
from amussis.engine._plan.triage.strategist_data import dimension_trajectories
from amussis.intelligence.narrative.action_engine import _impact_calculator
from amussis.engine._scoring.state_integration import (
    _carried_forward_checks,
    recompute_stats,
)
from amussis.app.runners.triage.stage_validation import (
    _validate_observe_stage,
    _validate_reflect_stage,
)
from amussis.app.commands.review.importing.cmd import (
    _has_refreshable_scorecard_context,
)
from amussis.engine._state.schema import ensure_state_defaults
from amussis.engine._state.schema_scores import (
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
)
from amussis.engine.planning.render import _plan_dimension_table, _plan_header
from amussis.engine.planning.render_sections import summary_lines
from amussis.engine.planning.scorecard_dimensions import (
    collapse_elegance_dimensions,
    is_unassessed_subjective_placeholder,
    limit_scorecard_dimensions,
    prepare_scorecard_dimensions,
)
from amussis.engine.planning.scorecard_projection import (
    all_subjective_entries,
    scorecard_dimension_cli_keys,
    scorecard_dimensions_payload,
    scorecard_subjective_entries,
)
from amussis.app.output.scorecard import _scorecard_ignore_warning
from amussis.intelligence.narrative.reminders_rules_primary import (
    _ignore_suppression_reminder,
)
from amussis.intelligence.narrative.signals import compute_risk_flags
from amussis.intelligence.narrative.dimensions import (
    _analyze_debt,
    _analyze_dimensions,
    _lowest_dimensions,
)
from amussis.engine._work_queue.core import build_work_queue
from amussis.engine._work_queue.models import QueueBuildOptions
from amussis.engine._work_queue.ranking import item_sort_key
from amussis.engine._work_queue.ranking_output import item_explain
from amussis.engine._work_queue.synthetic_workflow import (
    build_communicate_score_item,
    build_score_checkpoint_item,
)
from amussis.intelligence.narrative.headline import compute_headline
from amussis.intelligence.narrative.phase import detect_phase
from amussis.state import empty_state, make_issue

DIMENSION = "Code quality"

def _state(*statuses: str, potential: int = 4) -> dict:
    """A state whose lowest dimension is ``DIMENSION`` via ``unused`` findings."""
    state = empty_state()
    for index, status in enumerate(statuses):
        issue = make_issue(
            "unused",
            "src/a.py",
            f"unused::src/a.py::{index}",
            tier=3,
            confidence="high",
            summary="finding",
        )
        issue["status"] = status
        state["work_items"][issue["id"]] = issue
    state["potentials"] = {"python": {"unused": potential}}
    state["lang"] = "python"
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_count"] = 1
    recompute_stats(state)
    return state

def _null_detectors(state: dict, dimension: str = DIMENSION) -> dict:
    """Corrupt one dimension the way a hand-edited or older state file can."""
    state["dimension_scores"][dimension]["detectors"] = None
    return state

def test_scorecard_projection_survives_a_null_detector_payload() -> None:
    """The proven ``status`` crash site: a null map must read as absent."""
    state = _null_detectors(_state("open", "open"))

    rows = prepare_scorecard_dimensions(state)
    entries = scorecard_subjective_entries(state, dim_scores=state["dimension_scores"])
    everything = all_subjective_entries(state, dim_scores=state["dimension_scores"])

    assert DIMENSION in {name for name, _ in rows}
    # Null detectors cannot prove a dimension is subjective, so it is not
    # reported as one.
    assert all(entry["name"] != DIMENSION for entry in entries)
    assert all(entry["name"] != DIMENSION for entry in everything)

def test_subjective_placeholder_is_not_asserted_from_a_malformed_payload() -> None:
    """``False`` means "cannot tell", never "it is a placeholder"."""
    payload = {"score": 0, "failing": 0, "checks": 0, "detectors": None}

    assert is_unassessed_subjective_placeholder(payload) is False
    # ... so a malformed entry is treated as mechanical rather than hidden.
    rows = limit_scorecard_dimensions(
        [("Unscored", payload), ("Other", {"checks": 1, "detectors": {}})],
        lang_key="python",
        max_rows=1,
    )
    assert rows == [("Unscored", payload)]

def test_cli_keys_fall_back_when_the_component_list_is_malformed() -> None:
    """A missing component list yields the documented default keys."""
    assert scorecard_dimension_cli_keys("Elegance (combined)", {"detectors": None}) == [
        "high_level_elegance",
        "mid_level_elegance",
        "low_level_elegance",
    ]
    assert scorecard_dimension_cli_keys(
        "Elegance (combined)",
        {"detectors": {"subjective_assessment": {"components": None}}},
    ) == [
        "high_level_elegance",
        "mid_level_elegance",
        "low_level_elegance",
    ]
    assert scorecard_dimension_cli_keys(
        "Abstraction fit",
        {"detectors": {"subjective_assessment": {"components": "abstraction"}}},
    ) == ["abstraction_fitness"]

def test_health_score_survives_a_null_detector_payload() -> None:
    """A null map reads as absent, so the score is the same as an empty map."""
    state = _state("open", "open")
    dims = state["dimension_scores"]
    corrupted = _null_detectors(_state("open", "open"))["dimension_scores"]
    as_empty = {name: dict(data) for name, data in corrupted.items()}
    as_empty[DIMENSION]["detectors"] = {}

    assert compute_health_score(corrupted) == compute_health_score(as_empty)
    assert compute_health_breakdown(corrupted)["overall_score"] == pytest.approx(
        compute_health_breakdown(as_empty)["overall_score"]
    )
    assert compute_health_score(dims) > 0

def test_plan_dimension_table_survives_a_null_detector_payload() -> None:
    """The plan's health table renders the stored measurement unchanged."""
    state = _null_detectors(_state("open", "open"))

    lines = _plan_dimension_table(state)

    assert any(DIMENSION in line for line in lines)

def test_show_resolution_survives_a_null_detector_payload() -> None:
    """``show`` resolves a subjective dimension without asserting a kind."""
    state = _null_detectors(_state("open", "open"), "Abstraction fit")

    resolved = resolve_entity("abstraction_fit", state)

    assert resolved.kind == "dimension"
    # A null map cannot prove the dimension is subjective, so it is not
    # reported as one.
    assert resolved.is_subjective is False

def test_narrative_analysis_survives_a_null_detector_payload() -> None:
    """Narrative analysis reports the dimension without a detector impact."""
    state = _null_detectors(_state("open", "open"))
    dims = state["dimension_scores"]

    lowest = _lowest_dimensions({DIMENSION: dims[DIMENSION]}, {"unused": 4})

    assert len(lowest) == 1
    assert lowest[0]["name"] == DIMENSION
    # No detector payload means no estimate; it must not be reported as
    # subjective either, since a null map cannot prove that.
    assert lowest[0]["impact"] == 0.0
    assert "subjective" not in lowest[0]
    # The full analysis still completes.
    assert _analyze_dimensions(dims, [], state)["lowest_dimensions"]

def test_scan_reporting_survives_a_null_detector_payload() -> None:
    """The post-scan tables split a malformed dimension as mechanical."""
    state = _null_detectors(_state("open", "open"))

    mechanical, subjective = _split_dimension_scores(state, state["dimension_scores"])
    entries = scorecard_dimension_entries(state, dim_scores=state["dimension_scores"])

    assert DIMENSION in {name for name, _ in mechanical}
    assert all(name != DIMENSION for name, _ in subjective)
    assert DIMENSION in {entry["name"] for entry in entries}

def test_focus_line_survives_a_null_detector_payload(capsys, monkeypatch) -> None:
    """With no scorable payload at all the line prints no delta, not zero."""
    state = _null_detectors(_state("open", "open"))
    state["dimension_scores"][DIMENSION]["strict_detectors"] = None
    monkeypatch.setattr(status_render, "colorize", lambda text, _style=None: text)

    status_render.show_focus_suggestion(state["dimension_scores"], state)

    out = capsys.readouterr().out
    assert f"Focus: {DIMENSION}" in out
    assert "fix 2 items" in out
    # A payload that cannot be scored yields no point estimate, not a zero.
    assert "pts" not in out

def test_focus_line_survives_a_null_strict_detector_payload(
    capsys, monkeypatch
) -> None:
    """A null strict channel is rebuilt from findings, not silently dropped."""
    state = _state("open", "open", "wontfix", "wontfix")
    state["dimension_scores"][DIMENSION]["strict_detectors"] = None
    monkeypatch.setattr(status_render, "colorize", lambda text, _style=None: text)

    status_render.show_focus_suggestion(state["dimension_scores"], state)

    out = capsys.readouterr().out
    assert f"Focus: {DIMENSION} (0.0%)" in out
    assert "fix 4 items" in out
    assert "+100.0 pts" in out

def test_status_cli_renders_with_a_null_detector_payload(tmp_path) -> None:
    """End to end: ``status`` on a state file with ``detectors: null``."""
    state = _null_detectors(_state("open", "open", "wontfix", "wontfix"))
    state_path = tmp_path / "state.json"
    # Written as raw JSON on purpose: the normal writer would recompute the
    # dimension, and the point is that a loadable file with a null map renders.
    state_path.write_text(json.dumps(state))
    assert json.loads(state_path.read_text())["dimension_scores"][DIMENSION][
        "detectors"
    ] is None

    environment = dict(os.environ)
    source = str(Path(__file__).resolve().parents[3])
    environment["PYTHONPATH"] = source + os.pathsep + environment.get("PYTHONPATH", "")
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-B", "-m", "amussis", "--lang", "python", "status",
         "--state", str(state_path)],
        cwd=tmp_path,
        env=environment,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Focus: {DIMENSION}" in result.stdout
    assert "Traceback" not in result.stderr

# ---------------------------------------------------------------------------
# Numeric fields: a value that is not a number must not be reported as one.
# Before these guards one dimension had three answers — the focus line read a
# corrupt score as 100.0 ("perfect"), the aggregate raised ``TypeError`` on
# ``None``, and the dimension table raised on a missing key. A *numeric string*
# is not corrupt: legacy/hand-edited state stores ``"85"`` and that is a
# measurement, so it must keep reading as 85.0.
# ---------------------------------------------------------------------------


#: Values that are not numbers at all. Each must read as the site's documented
#: default, and no command may raise.
NOT_A_NUMBER: tuple[object, ...] = (
    None,
    True,
    {},
    [],
    "abc",
    "",
    float("nan"),
    float("inf"),
)


def _corrupt(dimension: str, **fields: object) -> dict:
    """One dimension's payload with the given fields overwritten."""
    entry: dict = {
        "score": 40.0,
        "strict": 40.0,
        "checks": 4,
        "failing": 2,
        "tier": 3,
        "detectors": {"unused": {"potential": 4, "weighted_failures": 2.0, "failing": 2}},
    }
    entry.update(fields)
    return {dimension: entry}


def test_score_reader_has_no_perfect_default() -> None:
    """``_score`` returns *None* for a non-number — never a fabricated 100.0."""
    for malformed in NOT_A_NUMBER:
        assert status_render._score(malformed) is None
    # A real zero is a measurement, not a missing value; a numeric string is a
    # measurement a legacy state legitimately stores.
    assert status_render._score(0.0) == 0.0
    assert status_render._score(40) == 40.0
    assert status_render._score("85") == 85.0


def test_health_score_reads_a_non_number_score_as_absent() -> None:
    """A non-number score scores exactly like an absent one, and never raises."""
    absent = compute_health_score(_corrupt(DIMENSION, score=0.0, strict=0.0))
    strict_absent = compute_health_score(
        _corrupt(DIMENSION, strict=0.0), score_key="strict"
    )

    for malformed in NOT_A_NUMBER:
        assert compute_health_score(_corrupt(DIMENSION, score=malformed)) == absent
        assert (
            compute_health_score(
                _corrupt(DIMENSION, strict=malformed), score_key="strict"
            )
            == strict_absent
        )

    # A numeric string is a measurement, so it scores as the number it spells.
    assert compute_health_score(_corrupt(DIMENSION, score="85")) == 85.0


def test_focus_line_never_reports_an_unreadable_score_as_perfect(
    capsys, monkeypatch
) -> None:
    """An unreadable score is not 100%: the line stays silent instead."""
    monkeypatch.setattr(status_render, "colorize", lambda text, _style=None: text)

    for malformed in NOT_A_NUMBER:
        state = _state("open", "open")
        state["dimension_scores"][DIMENSION]["score"] = malformed
        state["dimension_scores"][DIMENSION]["strict"] = malformed

        status_render.show_focus_suggestion(state["dimension_scores"], state)

        out = capsys.readouterr().out
        assert "Focus:" not in out
        assert "100.0%" not in out

def test_focus_line_reads_a_numeric_string_as_the_score_it_spells(
    capsys, monkeypatch
) -> None:
    """A legacy ``"40"`` is 40%, not 100% and not silence."""
    monkeypatch.setattr(status_render, "colorize", lambda text, _style=None: text)
    state = _state("open", "open")
    state["dimension_scores"][DIMENSION]["score"] = "40"
    state["dimension_scores"][DIMENSION]["strict"] = "40"

    status_render.show_focus_suggestion(state["dimension_scores"], state)

    out = capsys.readouterr().out
    assert f"Focus: {DIMENSION} (40.0%)" in out


def test_lowest_dimension_ranking_skips_an_unreadable_score() -> None:
    """Unrankable dimensions are skipped, not compared and not treated as best."""
    readable = {"Code quality": {"score": 70.0, "strict": 70.0}}
    assert find_lowest_dimension(readable, []) == "Code quality"

    for malformed in NOT_A_NUMBER:
        dims = {"Security": {"score": malformed, "strict": malformed}, **readable}
        assert find_lowest_dimension(dims, []) == "Code quality"

    # An entry with neither score key used to raise KeyError.
    assert find_lowest_dimension({"Security": {"detectors": {}}}, []) is None
    assert find_lowest_dimension({}, []) is None

    # A numeric string ranks as the number it spells.
    assert (
        find_lowest_dimension({"Security": {"score": "40", "strict": "40"}}, [])
        == "Security"
    )


def test_elegance_collapse_refuses_to_average_an_unreadable_score() -> None:
    """No invented component value: the rows stay separate when one is unreadable."""
    clean = [
        ("High elegance", {"score": 80.0, "strict": 70.0}),
        ("Mid elegance", {"score": 60.0, "strict": 50.0}),
        ("Low elegance", {"score": 100.0, "strict": 90.0}),
    ]
    assert [name for name, _ in collapse_elegance_dimensions(clean, lang_key="python")] == [
        "Elegance"
    ]

    for malformed in NOT_A_NUMBER:
        corrupted = [
            ("High elegance", {"score": malformed, "strict": 70.0}),
            *clean[1:],
        ]
        collapsed = collapse_elegance_dimensions(corrupted, lang_key="python")
        assert [name for name, _ in collapsed] == [
            "High elegance",
            "Mid elegance",
            "Low elegance",
        ]

    # A numeric string averages like the number it spells.
    spelled = [("High elegance", {"score": "80", "strict": "70"}), *clean[1:]]
    assert [name for name, _ in collapse_elegance_dimensions(spelled, lang_key="python")] == [
        "Elegance"
    ]


def test_scorecard_payload_degrades_unreadable_numbers() -> None:
    """The JSON payload keeps its declared numeric shape with absent defaults."""
    state = {
        "dimension_scores": _corrupt(
            DIMENSION, score=None, strict=True, checks="x", failing={}, tier=[]
        )
    }

    payload = scorecard_dimensions_payload(state)

    assert payload == [
        {
            "name": DIMENSION,
            "score": 0.0,
            "strict": 0.0,
            "checks": 0,
            "failing": 0,
            "tier": 3,
            "subjective": False,
        }
    ]

def test_scorecard_payload_reads_numeric_strings_as_their_number() -> None:
    """A legacy state storing ``"85"`` reports 85.0, not 0.0."""
    state = {
        "dimension_scores": _corrupt(
            DIMENSION, score="85", strict="70", checks="4", failing="2", tier="2"
        )
    }

    payload = scorecard_dimensions_payload(state)

    assert payload == [
        {
            "name": DIMENSION,
            "score": 85.0,
            "strict": 70.0,
            "checks": 4,
            "failing": 2,
            "tier": 2,
            "subjective": False,
        }
    ]


def test_prepare_scorecard_dimensions_keeps_a_row_with_an_unreadable_check_count() -> None:
    """An unreadable count is not evidence of "no data", so the row stays."""
    kept = prepare_scorecard_dimensions(
        {"dimension_scores": _corrupt(DIMENSION, checks=None)}
    )
    assert [name for name, _ in kept] == [DIMENSION]

    # An *absent* count is still no evidence — the historical filter is kept.
    absent = _corrupt(DIMENSION)
    del absent[DIMENSION]["checks"]
    assert prepare_scorecard_dimensions({"dimension_scores": absent}) == []


def test_truncation_keeps_a_row_with_an_unreadable_score() -> None:
    """The cap drops the healthiest rows; an unreadable one is not healthiest."""
    subjective = {"detectors": {"subjective_assessment": {"potential": 4}}}
    active = [
        ("Zeta", {**subjective, "score": 90.0, "strict": None}),
        ("Omega", {**subjective, "score": 95.0, "strict": 95.0}),
        ("Alpha", {**subjective, "score": 99.0, "strict": 99.0}),
        ("Code quality", {"score": 50.0, "strict": 50.0, "checks": 4, "detectors": {}}),
    ]

    limited = limit_scorecard_dimensions(active, lang_key="python", max_rows=2)

    assert [name for name, _ in limited] == ["Code quality", "Zeta"]

    # A numeric string ranks as the number it spells. Read as "unreadable",
    # Zeta would sort ahead of every readable row and be kept; read as 99.0 it
    # is the healthiest extra and the cap drops it, keeping Omega (95.0).
    spelled = [
        ("Zeta", {**subjective, "score": "99", "strict": "99"}),
        *active[1:],
    ]
    assert [
        name
        for name, _ in limit_scorecard_dimensions(
            spelled, lang_key="python", max_rows=2
        )
    ] == ["Code quality", "Omega"]


def test_objective_table_renders_an_out_of_range_score_as_na(capsys) -> None:
    """A persisted 500 must not draw a 500% cell and a full bar.

    The aggregate clamps it to the best in-domain value (arithmetic has to
    produce a number), so a table printing ``500.0%`` beside an ``overall
    100.0`` headline would be two answers for one persisted value.
    """
    render_objective_dimensions(
        {"Code quality": {"score": 500, "strict": -5, "checks": 4}},
        lowest_name="Code quality",
        bar_len=4,
    )
    out = capsys.readouterr().out
    assert out.count("n/a") == 2
    assert "500" not in out
    assert "█" not in out

def test_objective_table_renders_an_unreadable_score_as_na(capsys) -> None:
    """The table prints ``n/a`` rather than raising on a corrupt percentage."""
    render_objective_dimensions(
        {"Code quality": {"score": None, "strict": True, "checks": 4}},
        lowest_name=None,
        bar_len=4,
    )
    out = capsys.readouterr().out
    assert out.count("n/a") == 2
    assert "100.0%" not in out

    render_objective_dimensions(
        {"Code quality": {"score": 55.5, "strict": 50.0, "checks": 12}},
        lowest_name=None,
        bar_len=4,
    )
    out = capsys.readouterr().out
    assert "55.5%" in out
    assert "50.0%" in out

def test_objective_table_prints_n_a_for_an_unreadable_check_count(capsys) -> None:
    """A corrupt ``checks`` prints ``n/a``, never a confident ``0``.

    The cell did ``int(coerce_number(..., default=0.0) or 0)``, so a persisted
    ``"x"`` rendered "0" — a claim that the dimension was measured and came
    back empty, right next to a score that said ``n/a``.
    """
    for malformed in NOT_A_NUMBER:
        render_objective_dimensions(
            {"Code quality": {"score": 55.5, "strict": 50.0, "checks": malformed}},
            lowest_name=None,
            bar_len=4,
        )
        out = capsys.readouterr().out
        assert "n/a" in out
        assert "0" not in out.split("55.5%")[0].replace("Code quality", "")

    render_objective_dimensions(
        {"Code quality": {"score": 55.5, "strict": 50.0, "checks": 12}},
        lowest_name=None,
        bar_len=4,
    )
    assert "     12" in capsys.readouterr().out


def test_objective_table_prints_a_numeric_string_score(capsys) -> None:
    """``"85"`` prints as 85.0%, not ``n/a`` and not a crash."""
    render_objective_dimensions(
        {"Code quality": {"score": "85", "strict": "70", "checks": "4"}},
        lowest_name=None,
        bar_len=4,
    )
    out = capsys.readouterr().out
    assert "85.0%" in out
    assert "70.0%" in out
    assert "n/a" not in out

def test_persisted_top_level_scores_read_through_the_same_helper() -> None:
    """The state-level score accessors agree with every other numeric read.

    ``isinstance(value, int | float)`` accepted ``True`` as 1.0 (a persisted
    ``true`` is not a score) and rejected ``"85"`` (a legacy file's score).
    """
    getters = {
        "overall_score": get_overall_score,
        "objective_score": get_objective_score,
        "strict_score": get_strict_score,
        "verified_strict_score": get_verified_strict_score,
    }
    for key, getter in getters.items():
        assert getter({key: 85}) == 85.0
        assert getter({key: "85"}) == 85.0
        assert getter({key: 0.0}) == 0.0
        for malformed in NOT_A_NUMBER:
            assert getter({key: malformed}) is None
        assert getter({}) is None

def test_narrative_analysis_survives_unreadable_dimension_numbers() -> None:
    """Narrative ranking/gap/debt skip a dimension they cannot read.

    ``_lowest_dimensions`` compared ``ds["strict"]`` directly, so a persisted
    ``"40"`` raised ``TypeError: '<' not supported between instances of 'str'
    and 'int'`` and took the whole ``status`` command down.
    """
    for malformed in NOT_A_NUMBER:
        dims = {
            DIMENSION: {"score": malformed, "strict": malformed, "failing": 2},
            "Security": {"score": 70.0, "strict": 70.0, "failing": 0},
        }
        history = [{"dimension_scores": {DIMENSION: {"score": malformed}}} for _ in range(4)]

        analysis = _analyze_dimensions(dims, history, empty_state())

        # Only the readable dimension is reported, and nothing raised.
        assert [entry["name"] for entry in analysis["lowest_dimensions"]] == [
            "Security"
        ]
        assert analysis["biggest_gap_dimensions"] == []
        assert analysis["stagnant_dimensions"] == []

def test_narrative_analysis_reads_a_numeric_string_score() -> None:
    """A legacy ``"40"`` ranks as 40.0 rather than crashing or being skipped."""
    dims = {
        DIMENSION: {"score": "40", "strict": "40", "failing": "2"},
        "Security": {"score": "70", "strict": "70", "failing": "0"},
    }

    analysis = _analyze_dimensions(dims, [], empty_state())

    lowest = analysis["lowest_dimensions"]
    assert [entry["name"] for entry in lowest] == [DIMENSION, "Security"]
    assert lowest[0]["strict"] == 40.0
    assert lowest[0]["failing"] == 2


def test_plan_dimension_table_renders_unreadable_numbers_as_na() -> None:
    """``plan``'s markdown table degrades instead of raising.

    The table did ``score_val = ds.get("score", 100)`` and then ``score_val <
    93``, so a persisted ``"x"`` raised
    ``TypeError: '<' not supported between instances of 'str' and 'int'`` and a
    missing score printed as a clean 100.0%.
    """
    for malformed in NOT_A_NUMBER:
        state = _state("open")
        state["dimension_scores"][DIMENSION].update(
            score=malformed, strict=malformed, failing=malformed, checks=malformed
        )

        table = "\n".join(_plan_dimension_table(state))

        row = next(line for line in table.splitlines() if line.startswith("| Code quality"))
        # Score, strict, checks and issues all say "unknown" — never a
        # fabricated 100.0% score or a "0 checks / 0 issues" clean bill.
        assert row.count("n/a") == 4
        assert "100.0%" not in row


def test_plan_dimension_table_reads_a_numeric_string_score() -> None:
    """A legacy ``"40"`` prints as 40.0% and keeps the bold-below-93 mark."""
    state = _state("open")
    state["dimension_scores"][DIMENSION].update(
        score="40", strict="40", failing="2", checks="4"
    )

    table = "\n".join(_plan_dimension_table(state))

    row = next(line for line in table.splitlines() if line.startswith("| **Code quality**"))
    assert "40.0%" in row
    assert "| 4 |" in row
    assert "| 2 |" in row


def test_merge_potentials_ignores_an_unreadable_count() -> None:
    """A corrupt potential cannot poison the denominator with a string.

    ``merged.get(detector, 0) + count`` raised
    ``TypeError: unsupported operand type(s) for +: 'int' and 'str'`` for a
    persisted ``"x"``, which crashed ``status`` before it rendered a line.
    """
    for malformed in NOT_A_NUMBER:
        merged = merge_potentials(
            {"python": {"unused": malformed, "orphaned": 3}, "rust": {"unused": 2}}
        )
        # The unreadable count contributes nothing; the readable ones still sum.
        assert merged["unused"] == 2
        assert merged["orphaned"] == 3


def test_merge_potentials_reads_a_numeric_string_count() -> None:
    """A legacy ``"4"`` potential counts as 4, not as absent."""
    assert merge_potentials({"python": {"unused": "4"}, "rust": {"unused": "2"}}) == {
        "unused": 6
    }


def test_scan_history_snapshot_survives_a_partial_dimension_payload() -> None:
    """The snapshot is written on every scan, so it cannot index blindly.

    ``{"score": ds["score"]}`` raised ``KeyError: 'score'`` for a dimension whose
    payload had only ``strict``/``detectors``, and ``state["stats"]["open"]``
    raised ``KeyError: 'open'`` for a state without stats. A ``"x"`` was also
    recorded verbatim, and ``500`` became a trend's all-time high because
    ``score_trajectory`` only checks that the value is a float.
    """
    state = empty_state()
    state["stats"] = {"open": 0}
    state["dimension_scores"] = {
        DIMENSION: {"strict": 40.0, "detectors": {"unused": {"potential": 4}}},
    }
    snapshot = _scan_score_snapshot(state)
    assert snapshot["dimension_scores"] == {DIMENSION: {"score": None, "strict": 40.0}}

    for corrupt in (500, -5, "x", None):
        state["dimension_scores"] = {DIMENSION: {"score": corrupt, "strict": corrupt}}
        row = _scan_score_snapshot(state)["dimension_scores"][DIMENSION]
        assert row == {"score": None, "strict": None}

    state["dimension_scores"] = {DIMENSION: {"score": 40.0, "strict": "x"}}
    row = _scan_score_snapshot(state)["dimension_scores"][DIMENSION]
    # Absent strict takes the stored convention; a corrupt one stays unknown
    # instead of borrowing the lenient score (strict is at most lenient).
    assert row == {"score": 40.0, "strict": None}

    state["stats"] = {}
    assert _scan_score_snapshot(state)["open"] == 0


def test_dimension_trajectory_does_not_borrow_a_corrupt_strict_score() -> None:
    """A corrupt strict recorded as the lenient score makes a trend read flat.

    The rule holds for both rows the function reads: the history entries and
    the live ``dimension_scores``. The live row is the same persisted payload,
    so a corrupt ``strict`` there used to re-enter the series through the
    lenient score and land in triage's headroom estimate.
    """
    history = [
        {"dimension_scores": {DIMENSION: {"score": 40.0, "strict": None}}},
    ]
    assert dimension_trajectories(history, {}, {}, window=5) == {}

    history = [{"dimension_scores": {DIMENSION: {"score": 40.0}}}]
    assert dimension_trajectories(history, {}, {}, window=5)[DIMENSION].strict_scores == [
        40.0
    ]

    live = {DIMENSION: {"score": 40.0, "strict": "x"}}
    trajectory = dimension_trajectories([], live, {}, window=5)[DIMENSION]
    assert trajectory.strict_scores == []
    assert trajectory.headroom == 0.0

    assert dimension_trajectories(
        [], {DIMENSION: {"score": 40.0}}, {}, window=5
    )[DIMENSION].strict_scores == [40.0]


def test_next_dimension_context_renders_corrupt_numbers_as_na(capsys) -> None:
    """``f"{score:.1f}"`` raised on a persisted string and printed ``500.0%``."""
    from amussis.engine._scoring.policy.core import DIMENSIONS

    dimension = DIMENSIONS[0]
    detector = dimension.detectors[0]
    for malformed in NOT_A_NUMBER + (500, -5):
        render_dimension_context(
            detector,
            {dimension.name: {"score": malformed, "strict": malformed, "checks": malformed, "failing": malformed}},
            colorize_fn=lambda text, _style: text,
            get_dimension_for_detector_fn=lambda _detector: dimension,
        )
        out = capsys.readouterr().out
        assert "n/a" in out
        assert "500.0%" not in out

    render_dimension_context(
        detector,
        {dimension.name: {"score": 40.0, "strict": 30.0, "checks": 400.0, "failing": 2}},
        colorize_fn=lambda text, _style: text,
        get_dimension_for_detector_fn=lambda _detector: dimension,
    )
    out = capsys.readouterr().out
    assert "40.0%" in out
    assert "30.0%" in out
    # A float count is a whole count: ``{checks:,}`` printed "400.0".
    assert "2 of 400 checks failing" in out


def test_progression_dimension_snapshot_drops_unreadable_scores() -> None:
    """The event log recorded a persisted ``"x"`` and a ``500`` verbatim."""
    assert _dimensions_snapshot(
        {
            "dimension_scores": {
                "A": {"score": "x", "strict": 500},
                "B": {"score": 40, "strict": None},
                "C": {"score": 500},
            }
        }
    ) == {"B": {"score": 40.0}}


def test_impact_calculator_survives_a_dimension_without_a_score() -> None:
    """``values["score"]`` raised ``KeyError`` for a partial dimension row."""
    state = {"potentials": {"python": {"unused": 4}}}
    for payload in ({}, {"score": "x"}):
        assert _impact_calculator({DIMENSION: payload}, state)("unused", 1) == 0.0


def test_stored_aggregate_scores_reject_an_out_of_domain_value() -> None:
    """``overall 500.0/100`` is a self-contradicting headline.

    The stored aggregates are read through the same domain rule as every other
    score, so a corrupt one routes to the existing "scores unavailable" path
    instead of being printed as a number above the documented maximum.
    """
    for accessor, key in (
        (get_overall_score, "overall_score"),
        (get_objective_score, "objective_score"),
        (get_strict_score, "strict_score"),
        (get_verified_strict_score, "verified_strict_score"),
    ):
        for corrupt in (500, -5, 100.5):
            assert accessor({key: corrupt}) is None
        for readable in (0.0, 40.0, 100.0, "85"):
            assert accessor({key: readable}) is not None


def test_scan_scorecard_entries_survive_unreadable_dimension_numbers() -> None:
    """The scan report's own scorecard reads through the same helper.

    ``scorecard_dimension_entries`` did ``float(data.get("score", 0.0))`` and
    ``int(data.get("failing", 0))`` on persisted rows, so a null score raised
    ``TypeError: float() argument must be a string or a real number, not
    'NoneType'`` while printing a scan report.
    """
    for malformed in NOT_A_NUMBER:
        state = _state("open")
        state["dimension_scores"][DIMENSION].update(
            score=malformed, strict=malformed, failing=malformed, checks=malformed
        )

        entry = next(
            item for item in scorecard_dimension_entries(state) if item["name"] == DIMENSION
        )

        # Unknown, not zero, for every number in the entry: this dict is what a
        # renderer *and* a JSON consumer read, and a fabricated 0.0 claims the
        # dimension was measured and came back terrible.
        assert entry["score"] is None
        assert entry["strict"] is None
        assert entry["failing"] is None
        assert entry["checks"] is None


def test_scan_scorecard_entries_read_a_numeric_string_and_reject_a_negative_count() -> None:
    """Legacy strings carry; a negative count is corrupt, not ``-5``."""
    state = _state("open")
    state["dimension_scores"][DIMENSION].update(
        score="40", strict="40", failing="3", checks="4"
    )
    entry = next(
        item for item in scorecard_dimension_entries(state) if item["name"] == DIMENSION
    )
    assert (entry["score"], entry["strict"], entry["failing"], entry["checks"]) == (
        40.0,
        40.0,
        3,
        4,
    )

    state["dimension_scores"][DIMENSION]["failing"] = -5
    entry = next(
        item for item in scorecard_dimension_entries(state) if item["name"] == DIMENSION
    )
    assert entry["failing"] is None


def test_plan_header_and_summary_survive_unreadable_stats() -> None:
    """The plan header and the addressed-summary read counts through the helper.

    Both did ``stats.get(key, 0) + …`` / ``sum(stats.get(key, 0) …)``, so a
    persisted ``"x"`` raised
    ``TypeError: unsupported operand type(s) for +: 'int' and 'str'`` (and the
    header printed the raw JSON value instead of a count).
    """
    for malformed in NOT_A_NUMBER:
        state = _state("open")
        state["stats"] = {
            "total": malformed,
            "open": malformed,
            "fixed": malformed,
            "wontfix": malformed,
            "deferred": malformed,
            "auto_resolved": malformed,
            "triaged_out": malformed,
        }

        header = "\n".join(_plan_header(state, state["stats"]))
        summary = summary_lines(state["stats"])[0]

        # Every count degraded to 0 instead of printing JSON or raising.
        assert "0 open | 0 fixed | 0 wontfix | 0 auto-resolved" in header
        assert "deferred" not in header
        assert summary == "- **0 open** / 0 total (100% addressed)"


def test_plan_header_and_summary_read_numeric_string_counts() -> None:
    """A legacy ``"3"`` count still reads as 3."""
    stats = {"open": "3", "fixed": "1", "wontfix": "2", "triaged_out": "1"}

    header = "\n".join(_plan_header(_state("open"), stats))
    summary = summary_lines(stats)[0]

    assert "3 open | 1 fixed | 2 wontfix | 0 auto-resolved | 1 deferred" in header
    # 3 open / 7 total, 1 deferred -> 3 addressed of 7.
    assert summary == "- **3 open** / 7 total (43% addressed · 1 deferred)"


def test_suppression_metrics_survive_unreadable_scan_history() -> None:
    """``status`` reads suppression counts from persisted ``scan_history``.

    ``int(entry.get("ignored", 0) or 0)`` raised
    ``ValueError: invalid literal for int() with base 10: 'x'`` and took the
    whole ``status`` command down before it rendered a line.
    """
    for malformed in NOT_A_NUMBER:
        metrics = suppression_metrics(
            {
                "scan_history": [
                    {
                        "ignored": malformed,
                        "raw_issues": malformed,
                        "suppressed_pct": malformed,
                        "ignore_patterns": malformed,
                    }
                ]
            }
        )

        assert metrics["last_ignored"] == 0
        assert metrics["last_raw_issues"] == 0
        assert metrics["last_suppressed_pct"] == 0.0
        assert metrics["recent_ignored"] == 0
        assert metrics["recent_raw_issues"] == 0
        assert metrics["recent_suppressed_pct"] == 0.0


def test_suppression_metrics_read_numeric_strings_and_clamp_negatives() -> None:
    """Legacy strings carry; a negative count cannot produce a negative share."""
    metrics = suppression_metrics(
        {"scan_history": [{"ignored": "2", "raw_issues": "5", "suppressed_pct": "40"}]}
    )
    assert (metrics["last_ignored"], metrics["last_raw_issues"]) == (2, 5)
    assert metrics["last_suppressed_pct"] == 40.0
    assert metrics["recent_suppressed_pct"] == 40.0

    negative = suppression_metrics(
        {"scan_history": [{"ignored": -3, "raw_issues": -1, "suppressed_pct": -50}]}
    )
    assert negative["last_ignored"] == 0
    assert negative["last_raw_issues"] == 0
    assert negative["last_suppressed_pct"] == 0.0


def test_score_recipe_keeps_a_zero_mechanical_average(capsys) -> None:
    """``0.0 or 100.0`` reported a 0.0 pool average as a perfect one.

    The recipe printed "Mechanical pool average: 100.0%" for a pool that
    averaged 0.0 — the "zero that scores clean" this whole guard exists to
    stop, inside the line that is supposed to explain the score.
    """
    show_score_model_breakdown(
        empty_state(),
        dim_scores={
            DIMENSION: {
                "score": 0.0,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        },
    )
    out = capsys.readouterr().out
    assert "Mechanical pool average: 0.0%" in out
    assert "Mechanical pool average: 100.0%" not in out


def test_low_dimension_hints_survive_an_unreadable_strict_score(capsys) -> None:
    """The ``strict >= 50`` ranking raised ``TypeError`` on a persisted ``"x"``."""
    for malformed in NOT_A_NUMBER:
        show_low_dimension_hints({DIMENSION: {"score": malformed, "strict": malformed}})
        assert "Needs attention" not in capsys.readouterr().out

    show_low_dimension_hints({DIMENSION: {"score": 10.0, "strict": 10.0}})
    assert "Needs attention" in capsys.readouterr().out


def test_scan_report_omits_an_unknown_pool_average() -> None:
    """An unreadable breakdown average is omitted, never printed as 100.0%.

    The old read was ``float(breakdown.get("mechanical_avg", 100.0) or 100.0)``:
    a legitimate 0.0 average printed as ``100.0%``, and a missing one invented
    a perfect pool. The recipe line is simply absent now.
    """
    lines = _score_recipe_lines(
        mech_frac=1.0, subj_frac=0.0, mech_avg=0.0, subj_avg=None
    )
    assert "Mechanical pool average: 0.0%" in lines

    lines = _score_recipe_lines(
        mech_frac=1.0, subj_frac=0.0, mech_avg=None, subj_avg=None
    )
    assert not any("pool average" in line for line in lines)


def test_scorecard_entries_and_payload_reject_an_out_of_range_score() -> None:
    """A projected value cannot carry a number outside the 0-100 domain.

    The entry feeds the work queue's "Subjective review needed: X (500.0%)"
    text, and the JSON payload feeds ``query.json``; both would report a
    measurement the domain does not allow. An unreadable ``score`` degrades to
    the documented absent default (0.0), exactly as a ``null`` score does.

    A present-but-corrupt ``strict`` must not borrow the lenient number (strict
    is at most lenient, so borrowing raises it to a better-than-real
    measurement). The two projections answer differently on purpose: the entry
    carries ``None`` so every ranking/filter consumer skips an unknown, while
    the payload keeps its declared numeric shape and degrades to the same 0.0
    absent default an unreadable ``score`` gets. An *absent* ``strict`` still
    takes the stored convention (the lenient score) in both.
    """
    data = {
        DIMENSION: {
            "score": 500,
            "strict": -5,
            "checks": 10,
            "detectors": {"subjective_assessment": {"dimension_key": "code_quality"}},
        }
    }
    state = {**empty_state(), "dimension_scores": data}

    entries = all_subjective_entries(state, dim_scores=data)
    assert [entry["score"] for entry in entries] == [0.0]
    assert [entry["strict"] for entry in entries] == [None]

    payload = scorecard_dimensions_payload(state, dim_scores=data)
    assert [row["score"] for row in payload] == [0.0]
    assert [row["strict"] for row in payload] == [0.0]

    # Absent strict keeps the stored convention in both projections.
    del data[DIMENSION]["strict"]
    absent_state = {**empty_state(), "dimension_scores": data}
    assert [e["strict"] for e in all_subjective_entries(absent_state, dim_scores=data)] == [0.0]
    assert [r["strict"] for r in scorecard_dimensions_payload(absent_state, dim_scores=data)] == [0.0]


def test_dimension_checks_reads_potentials_like_the_carried_helper() -> None:
    """A readable potential gets one answer; only one helper may say "unknown".

    ``_dimension_checks`` coerced ``checks`` through ``coerce_number`` but read
    the potentials with ``is_numeric``, so a legacy payload with only detector
    potentials got ``0.0`` from one helper and ``400.0`` from
    ``_carried_forward_checks`` — two answers from one rule.  That half still
    holds, and the readable-zero case still holds.

    The corrupt half must *not* agree.  ``_carried_forward_checks`` answers "how
    many checks can I recover to write back into the payload", so recovering
    nothing is ``0.0``; ``_dimension_checks`` answers "what is the sample size",
    and recovering nothing is *unknown*, not zero.  Sharing the ``0.0`` there is
    what made a carried 40% dimension weightless and the headline read 100.0.
    """
    payload = {"score": 40.0, "detectors": {"structural": {"potential": "400"}}}
    assert _dimension_checks(payload) == _carried_forward_checks(payload) == 400.0

    # A readable zero is a measured zero: the dimension really did sample
    # nothing, so it carries no weight.
    payload = {"score": 40.0, "detectors": {"structural": {"potential": 0}}}
    assert _dimension_checks(payload) == _carried_forward_checks(payload) == 0.0

    # A corrupt potential records no sample at all.  A negative one is corrupt
    # for the same reason a negative ``checks`` is — clamping it to zero put the
    # dimension back on the weightless path this distinction exists to close.
    for corrupt in ("x", -5, True, None, {}):
        payload = {"score": 40.0, "detectors": {"structural": {"potential": corrupt}}}
        assert _carried_forward_checks(payload) == 0.0
        assert _dimension_checks(payload) is None


def test_an_unknown_sample_size_never_reads_as_a_perfect_dimension() -> None:
    """A non-empty pool with no weight must not answer the empty-pool default.

    ``_pool_average(..., empty_default=100.0)`` is the documented first-scan
    result: nothing measured, so nothing drags the score.  A carried-forward
    dimension whose sample size could not be recovered used to take the same
    branch — ``_dimension_checks`` answered ``0.0`` for "no count and no
    potential", the row's effective weight fell to ``0.0``, the pool went
    weightless and the headline read a perfect ``100.0`` while the dimension
    table beside it printed ``40.0%``.  Nothing on screen explained the gap.

    The three encodings are different facts and now get three answers: an
    unknown size carries full weight, a recovered count carries its own weight,
    and a pool with no dimensions at all still reads ``100.0``.
    """
    def headline(prior: dict) -> tuple[float, float | None]:
        state = empty_state()
        state["potentials"] = {"python": {"unused": 0}}
        state["dimension_scores"] = {"File health": prior}
        _update_objective_health(state, {})
        entry = next(
            e
            for e in compute_health_breakdown(state["dimension_scores"])["entries"]
            if e["name"] == "File health"
        )
        return state["overall_score"], entry["checks"]

    # Sparse prior: a score, no count, no potentials.  Unknown sample.
    unknown_score, unknown_checks = headline({"score": 40.0, "detectors": {}})
    assert unknown_checks is None
    assert unknown_score == 40.0
    assert unknown_score != 100.0

    # Same dimension with a recovered sample size must land on the same number:
    # the fix is "unknown is not zero", not "unknown is special-cased".
    recovered_score, recovered_checks = headline(
        {"score": 40.0, "checks": 400, "detectors": {}}
    )
    assert recovered_checks == 400.0
    assert recovered_score == unknown_score == 40.0

    # A corrupt count is unknown, not a measurement of zero.
    for corrupt in ("x", -5, True, None):
        score, checks = headline({"score": 40.0, "checks": corrupt, "detectors": {}})
        assert checks is None, corrupt
        assert score == 40.0, corrupt

    # The documented first-scan result survives: nothing measured at all.
    empty = empty_state()
    empty["potentials"] = {"python": {"unused": 0}}
    _update_objective_health(empty, {})
    assert empty["dimension_scores"] == {}
    assert empty["overall_score"] == 100.0


def test_unknown_failing_count_yields_no_impact_estimate() -> None:
    """An unreadable count must not report a whole dimension's headroom.

    ``compute_score_impact`` divides a detector's ``weighted_failures`` by its
    ``failing`` count to get the average weight per issue. With no readable
    count it substituted ``1.0``, so one issue appeared to carry every weighted
    failure: a dimension at 40% over 400 checks with ``weighted_failures: 240``
    and no ``failing`` reported the entire headroom, ``+60.0 pts``, for fixing a
    single issue, against a true ``+0.2``. ``next`` asks for exactly that
    estimate (``issues_to_fix=1``), so a corrupt payload printed "fix 1 item for
    +60.0 pts" — the largest number the UI can show, invented from the field the
    payload never recorded.
    """
    dimension = {"score": 40.0, "strict": 40.0, "checks": 400, "failing": 240}

    def impact(detector_payload: dict, issues_to_fix: int) -> float:
        dims = {
            "File health": {**dimension, "detectors": {"structural": detector_payload}}
        }
        return compute_score_impact(
            dims, {"structural": 400}, "structural", issues_to_fix
        )

    recorded = {"potential": 400, "weighted_failures": 240.0, "failing": 240}
    assert impact(recorded, 1) == pytest.approx(0.2, abs=0.05)
    assert impact(recorded, 240) == pytest.approx(60.0, abs=0.1)

    # The legacy ``count`` key is the same measurement under its old name, so it
    # still estimates.
    legacy = {"potential": 400, "weighted_failures": 240.0, "count": 240}
    assert impact(legacy, 1) == pytest.approx(impact(recorded, 1), abs=0.05)

    # Absent, null, unreadable and a contradictory zero all mean "the average
    # weight per issue is unknown" — no estimate, rather than the full headroom.
    for corrupt in (None, "x", 0, -5, True):
        payload = {"potential": 400, "weighted_failures": 240.0, "failing": corrupt}
        assert impact(payload, 1) == 0.0, corrupt
        assert impact(payload, 240) == 0.0, corrupt
    absent = {"potential": 400, "weighted_failures": 240.0}
    assert impact(absent, 1) == 0.0
    assert impact(absent, 240) == 0.0


def test_percent_cell_says_na_outside_the_documented_domain() -> None:
    """A 500% cell would contradict the headline the aggregate clamps to 100."""
    assert format_percent_cell(500).strip() == "n/a"
    assert format_percent_cell(-5).strip() == "n/a"
    assert format_percent_cell(100.0001).strip() == "n/a"
    assert format_percent_cell(0.0).strip() == "0.0%"
    assert format_percent_cell(100).strip() == "100.0%"
    # An incomplete row must not round up to a perfect one. The tier table
    # computes ``resolved / total * 100`` at display time, so 9997 of 10000
    # reached the formatter as a raw float and printed ``100.0%``.
    assert format_percent_cell(99.96).strip() == "99.9%"
    assert format_percent_cell(99.95).strip() == "99.9%"


def test_health_score_treats_an_out_of_domain_score_as_absent() -> None:
    """A persisted 500 is corrupt input, not a perfect dimension.

    ``docs/scoring.md`` promises "a health score from 0 to 100", but the
    payload is persisted input: ``{"score": 500}`` produced ``overall = 500.0``
    and ``{"score": -5}`` produced ``-5.0``. Clamping the high end to 100.0 is
    not the fix either — it reports a corrupt value as the one score nobody
    investigates. Out-of-domain now takes the documented absent default (0.0),
    exactly as ``None`` and ``"x"`` already did, so the two corrupt spellings
    cannot disagree about the same dimension.
    """
    dims = {
        DIMENSION: {
            "score": 500,
            "checks": 400,
            "detectors": {"structural": {"potential": 400}},
        }
    }
    assert compute_health_score(dims) == 0.0

    dims[DIMENSION]["score"] = -5
    assert compute_health_score(dims) == 0.0

    for corrupt in (None, "x"):
        dims[DIMENSION]["score"] = corrupt
        assert compute_health_score(dims) == 0.0

    # In-domain values are untouched, including the real boundaries.
    for value in (0.0, 40.0, 100.0):
        dims[DIMENSION]["score"] = value
        assert compute_health_score(dims) == value


def test_negative_check_count_recovers_its_sample_from_potentials() -> None:
    """A negative count is corrupt, not "measured with an empty sample".

    ``max(0.0, float(checks))`` turned ``-5`` into a real zero, which
    ``_dimension_checks`` reads as "no sample": the dimension lost all weight
    and the headline rose for a dimension nobody could measure. Potentials
    still describe the sample, so they supply it — exactly as they already did
    for an unreadable count. A real ``0`` stays ``0``.
    """
    for corrupt in (-5, "x", None, {}):
        dims = {
            DIMENSION: {
                "score": 40.0,
                "checks": corrupt,
                "detectors": {"structural": {"potential": 400}},
            }
        }
        assert compute_health_score(dims) == 40.0

    zero = {
        DIMENSION: {
            "score": 40.0,
            "checks": 0,
            "detectors": {"structural": {"potential": 400}},
        }
    }
    # A real zero is a real zero: no sample means no weight, so the dimension
    # contributes nothing and the pool is empty.
    assert compute_health_score(zero) == 100.0


def test_scan_delta_row_skips_an_unreadable_prior_score() -> None:
    """The scan's "Moved" row compares the *persisted* pre-scan score.

    ``delta = new_score - old_score`` raised
    ``TypeError: unsupported operand type(s) for -: 'float' and 'str'`` after the
    scan had already persisted its results, so the whole command exited 1; the
    ``100`` default also reported a corrupt prior score as a perfect one.
    """
    for malformed in NOT_A_NUMBER:
        assert (
            _dimension_delta_entry(
                DIMENSION, {"score": malformed, "strict": malformed}, {"score": 80.0}
            )
            is None
        )
        assert (
            _dimension_delta_entry(
                DIMENSION, {"score": 80.0}, {"score": malformed, "strict": malformed}
            )
            is None
        )

    row = _dimension_delta_entry(
        DIMENSION, {"score": "40", "strict": "40"}, {"score": 80.0, "strict": 80.0}
    )
    assert row is not None
    assert (row[1], row[2], row[3]) == (40.0, 80.0, 40.0)


def test_scan_complete_event_omits_an_unreadable_dimension_delta() -> None:
    """The progression event had the same subtraction as the "Moved" row."""
    for malformed in NOT_A_NUMBER:
        event = build_scan_complete_event(
            {
                "dimension_scores": {DIMENSION: {"score": 80.0, "strict": 80.0}},
                "issues": {},
                "stats": {},
            },
            None,
            {"new": 0},
            lang="python",
            phase_before=None,
            execution_summary=None,
            prev_dimension_scores={
                DIMENSION: {"score": malformed, "strict": malformed}
            },
        )
        assert "dimension_deltas" not in event["payload"]

    event = build_scan_complete_event(
        {
            "dimension_scores": {DIMENSION: {"score": 80.0, "strict": 80.0}},
            "issues": {},
            "stats": {},
        },
        None,
        {"new": 0},
        lang="python",
        phase_before=None,
        execution_summary=None,
        prev_dimension_scores={DIMENSION: {"score": 40.0, "strict": 40.0}},
    )
    assert event["payload"]["dimension_deltas"] == {DIMENSION: 40.0}


def test_scan_llm_table_renders_unreadable_numbers_as_na(capsys) -> None:
    """The markdown table agents read must not raise or claim a clean zero.

    ``f"{score:.1f}"`` raised ``ValueError: Unknown format code 'f' for object
    of type 'str'`` (``TypeError`` for ``None``), and
    ``data.get("failing", 0)`` printed a confident ``0`` for a carried
    dimension whose count was dropped as unreadable.
    """
    for malformed in NOT_A_NUMBER:
        _print_dimension_table(
            empty_state(),
            {
                DIMENSION: {
                    "score": malformed,
                    "strict": malformed,
                    "failing": malformed,
                    "tier": 3,
                }
            },
        )
        out = capsys.readouterr().out
        assert "n/a" in out
        assert "0.0%" not in out

    _print_dimension_table(
        empty_state(),
        {DIMENSION: {"score": "40", "strict": "40", "failing": "2", "tier": 3}},
    )
    out = capsys.readouterr().out
    assert "40.0%" in out
    assert "| 2 |" in out


def test_subjective_integrity_snapshot_survives_unreadable_fields() -> None:
    """Recording scan history must not crash on a corrupt integrity verdict.

    ``int(integrity.get("matched_count", 0) or 0)`` raised ``ValueError`` on
    ``"x"``, and iterating a bare string ``reset_dimensions`` counted one reset
    per *character* (``"abc"`` -> 3) — a silent wrong answer.
    """
    for malformed in NOT_A_NUMBER:
        snapshot = _subjective_integrity_snapshot(
            {"status": "ok", "matched_count": malformed, "reset_dimensions": malformed}
        )
        assert snapshot is not None
        assert snapshot["matched_count"] == 0
        assert snapshot["reset_count"] == 0

    snapshot = _subjective_integrity_snapshot(
        {"status": "ok", "matched_count": "3", "reset_dimensions": ["a", "", None, "b"]}
    )
    assert snapshot is not None
    assert snapshot["matched_count"] == 3
    assert snapshot["reset_count"] == 2


def test_state_door_normalizes_a_non_finite_scan_count() -> None:
    """``scan_count: Infinity`` is valid JSON and took down every command.

    The door normalized counts with ``int(value)`` guarded by
    ``except (TypeError, ValueError)``; ``int(float("inf"))`` raises
    ``OverflowError``, which escaped and aborted the load before any command
    could render. ``reopen_count`` goes through the same helper.
    """
    for malformed in NOT_A_NUMBER:
        state = _state("wontfix")
        state["scan_count"] = malformed
        state["work_items"][next(iter(state["work_items"]))]["reopen_count"] = malformed
        ensure_state_defaults(state)
        assert state["scan_count"] == 0, malformed
        assert state["work_items"][next(iter(state["work_items"]))]["reopen_count"] == 0

    # A numeric string is a measurement, not corruption, and a negative count
    # is corrupt — it must not become a negative number either.
    state = _state("wontfix")
    state["scan_count"] = "7"
    ensure_state_defaults(state)
    assert state["scan_count"] == 7
    state["scan_count"] = -7
    ensure_state_defaults(state)
    assert state["scan_count"] == 0

    # A count past 2**53 must survive exactly: reading it through float would
    # silently change the number.
    exact = 2**60 + 1
    state["scan_count"] = exact
    ensure_state_defaults(state)
    assert state["scan_count"] == exact


def test_status_cli_survives_a_non_finite_scan_count(tmp_path) -> None:
    """End to end: the exact crash was ``status`` exiting 1 with OverflowError."""
    state = _state("open", "open", "wontfix", "wontfix")
    state_path = tmp_path / "state.json"
    # ``json.dumps`` writes ``Infinity`` bare, which ``json.loads`` accepts.
    state_path.write_text(json.dumps({**state, "scan_count": float("inf")}))

    environment = dict(os.environ)
    source = str(Path(__file__).resolve().parents[3])
    environment["PYTHONPATH"] = source + os.pathsep + environment.get("PYTHONPATH", "")
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-B", "-m", "amussis", "--lang", "python", "status",
         "--state", str(state_path)],
        cwd=tmp_path,
        env=environment,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "OverflowError" not in result.stderr
    assert f"Focus: {DIMENSION}" in result.stdout


# ---------------------------------------------------------------------------
# One count rule, six readers. Each of these used to reimplement
# "finite, non-negative, int()" by hand; four went through ``coerce_number``
# and silently truncated past 2**53, and two had grown their own variant.
# Agreement is enforced here rather than asserted in prose.
# ---------------------------------------------------------------------------

_COUNT_VALUES: tuple[object, ...] = (
    2**53 + 1,
    True,
    False,
    -3,
    "7",
    "3.9",
    float("nan"),
    float("inf"),
    None,
    "",
)


def _count_site_readings(value: object) -> dict[str, object]:
    """What each of the six count readers reports for one persisted value."""
    from amussis.app.commands.next.render_scoring import (
        render_dimension_context as _render_dimension_context,
    )
    from amussis.base.output.terminal import format_count_cell
    from amussis.engine._state.schema import _as_non_negative_int

    captured: list[str] = []
    _render_dimension_context(
        "unused",
        {DIMENSION: {"score": 40.0, "checks": 10, "failing": value}},
        colorize_fn=lambda text, _tone=None: captured.append(text) or text,
        get_dimension_for_detector_fn=lambda _det: SimpleNamespace(name=DIMENSION),
    )
    # The `next` line renders the cell inside "... ) (<count> of 10 checks failing)".
    next_cell = captured[0].split(") (")[-1].split(" of ")[0]

    return {
        "coerce_count": coerce_count(value),
        "format_count_cell": format_count_cell(value),
        "status._count": status_render._count(value),
        "dimensions._count_or_none": _count_or_none(value),
        "next.render_dimension_context": next_cell,
        "schema._as_non_negative_int": _as_non_negative_int(value, default=0),
    }


@pytest.mark.parametrize("value", _COUNT_VALUES)
def test_every_count_reader_agrees_on_one_value(value: object) -> None:
    """All six readers must report the same count, or the same absence.

    ``None``/``n/a``/``0``-as-default are the three spellings of "unreadable"
    at the three layers (arithmetic, display, schema default), so the assertion
    is on the *agreement*: a value either reads as one integer everywhere, or
    reads as absent everywhere.
    """
    readings = _count_site_readings(value)
    expected = coerce_count(value)

    assert readings["coerce_count"] == expected
    assert readings["status._count"] == expected
    assert readings["dimensions._count_or_none"] == expected
    # The schema door defaults instead of returning None, and clamps negatives
    # to 0; it must agree with the others whenever they have an answer.
    if expected is not None:
        assert readings["schema._as_non_negative_int"] == expected

    display = readings["format_count_cell"]
    next_cell = readings["next.render_dimension_context"]
    if expected is None:
        assert display == "n/a"
        assert next_cell == "n/a"
        assert readings["schema._as_non_negative_int"] == 0
    else:
        assert display == f"{expected:,}"
        assert next_cell == f"{expected:,}"


def test_the_count_rule_preserves_a_large_count_exactly() -> None:
    """Every reader must keep ``2**53 + 1`` exact, not round it through float."""
    value = 2**53 + 1
    assert coerce_count(value) == value
    assert status_render._count(value) == value
    assert _count_or_none(value) == value
    assert format_count_cell(value) == f"{value:,}"
    assert _count_site_readings(value)["next.render_dimension_context"] == f"{value:,}"


def test_render_item_explain_survives_an_unreadable_dimension_payload(capsys) -> None:
    """``--explain`` raised on the exact payloads the rest of the tree degrades.

    ``ds["score"]`` raised ``KeyError`` when the field was absent and
    ``f"{None:.1f}"`` raised ``TypeError`` when it was null. ``ds.get("failing",
    0)`` printed a confident ``(0 open issues)`` for a carried dimension whose
    count had been dropped as unreadable, and a stored ``"abc"``/``-3`` printed
    as-is.
    """
    for payload in (
        {"score": None},
        {},
        {"score": 500},
        {"score": 40.0},
        {"score": 40.0, "failing": None},
        {"score": 40.0, "failing": "abc"},
        {"score": 40.0, "failing": -3},
    ):
        render_scoring_mod.render_item_explain(
            item={"id": "unused::a.py::x", "detector": "unused", "explain": {}},
            detail={"count": 1},
            confidence="high",
            dim_scores={DIMENSION: payload},
            colorize_fn=lambda text, _tone=None: text,
            get_dimension_for_detector_fn=lambda _det: SimpleNamespace(name=DIMENSION),
        )
        out = capsys.readouterr().out
        assert "open issues" in out, payload
        assert "500.0%" not in out, payload
        assert "abc open" not in out, payload
        assert "-3 open" not in out, payload

    # The carried payload: the count was dropped, so the line must not invent 0.
    render_scoring_mod.render_item_explain(
        item={"id": "unused::a.py::x", "detector": "unused", "explain": {}},
        detail={"count": 1},
        confidence="high",
        dim_scores={
            DIMENSION: {
                "carried_forward": True,
                "checks": 10,
                "score": 40.0,
                "status": "carried",
                "strict": 40.0,
            }
        },
        colorize_fn=lambda text, _tone=None: text,
        get_dimension_for_detector_fn=lambda _det: SimpleNamespace(name=DIMENSION),
    )
    out = capsys.readouterr().out
    assert f"Dimension: {DIMENSION} at 40.0% (n/a open issues)" in out
    assert "(0 open issues)" not in out

    # The subjective branch printed "at None%"/"at abc%"/"at 500.0%".
    for payload in ({"score": None}, {}, {"score": "abc"}, {"score": 500}, "not-a-dict"):
        render_scoring_mod.render_item_explain(
            item={
                "id": "review::naming",
                "detector": "review",
                "detail": {"dimension": "naming_quality"},
                "explain": {},
            },
            detail={"count": 1},
            confidence="medium",
            dim_scores={"Naming quality": payload},
            colorize_fn=lambda text, _tone=None: text,
            get_dimension_for_detector_fn=lambda _det: None,
        )
        out = capsys.readouterr().out
        assert "at None%" not in out, payload
        assert "at abc%" not in out, payload
        assert "at 500.0%" not in out, payload


def test_triage_prompt_never_fabricates_a_dimension_count() -> None:
    """The triage model must not be told a carried dimension has 0 issues.

    ``data.get("failing", 0)`` printed ``0 issues`` when the count had been
    dropped as unreadable, and a measured ``500`` printed as ``500%``.
    """
    parts: list[str] = []
    _append_dimension_scores_section(
        parts,
        {
            "File health": {"carried_forward": True, "checks": 10, "score": 40.0},
            "Code quality": {"score": 500, "strict": 500, "failing": "abc"},
            "Naming quality": {"score": 80.0, "strict": 70.0, "failing": 2},
        },
    )
    rendered = "\n".join(parts)
    assert "- File health: 40.0% (strict: 40.0%, n/a issues)" in rendered
    assert "- Code quality: n/a (strict: n/a, n/a issues)" in rendered
    assert "- Naming quality: 80.0% (strict: 70.0%, 2 issues)" in rendered
    assert "0 issues" not in rendered
    assert "500%" not in rendered


_SUBJECTIVE = "Naming quality"


def _subjective_state(failing: object) -> dict:
    state = empty_state()
    state["dimension_scores"] = {
        _SUBJECTIVE: {
            "score": 60.0,
            "strict": 60.0,
            "checks": 10,
            "failing": failing,
            "tier": 4,
            "detectors": {
                "subjective_assessment": {
                    "potential": 10,
                    "pass_rate": 0.6,
                    "failing": 0,
                    "weighted_failures": 4.0,
                    "assessment_score": 60.0,
                    "dimension_key": "naming_quality",
                    "configured_weight": 1.0,
                    "components": [],
                }
            },
        }
    }
    return state


def test_unreadable_subjective_count_routes_to_the_review_queue() -> None:
    """A fabricated ``0`` made the report suggest a rerun that open issues block.

    ``scorecard_subjective_entries`` projected an unreadable ``failing`` as
    ``0``, so ``subjective_rerun_command`` took the "no open review issues"
    branch and printed ``review --prepare --force-review-rerun`` — while the
    readable count of 2 correctly routed to ``show review --status open``.
    """
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        state = _subjective_state(malformed)
        entries = scorecard_subjective_entries(state, dim_scores=state["dimension_scores"])
        assert entries, malformed
        assert entries[0]["failing"] is None, malformed
        assert subjective_rerun_command(entries) == "`amussis show review --status open`"

    # A readable count keeps its meaning in both directions.
    for count, expected in (
        (0, "`amussis review --prepare --force-review-rerun --dimensions naming_quality`"),
        (2, "`amussis show review --status open`"),
    ):
        state = _subjective_state(count)
        entries = scorecard_subjective_entries(state, dim_scores=state["dimension_scores"])
        assert entries[0]["failing"] == count
        assert subjective_rerun_command(entries) == expected


def test_unreadable_subjective_count_is_unknown_in_the_queue_and_helper() -> None:
    """The same fabricated zero reached the work queue and the `next` helper."""
    state = _subjective_state(None)

    low = _low_subjective_dimensions(state, state["dimension_scores"], threshold=85.0)
    assert low and low[0][2] is None

    # A stale dimension is queued; its count must stay unknown, not become 0.
    state["dimension_scores"][_SUBJECTIVE]["stale"] = True
    items = build_subjective_items(state, {}, threshold=85.0)
    assert items
    assert items[0]["detail"]["failing"] is None

    # A readable zero still reads as zero.
    state = _subjective_state(0)
    state["dimension_scores"][_SUBJECTIVE]["stale"] = True
    items = build_subjective_items(state, {}, threshold=85.0)
    assert items
    assert items[0]["detail"]["failing"] == 0


def test_corrupt_subjective_strict_is_skipped_or_na_never_a_number() -> None:
    """A present-but-corrupt ``strict`` must not reach the queue as a number.

    ``all_subjective_entries`` projects such a field as ``None``. The `next`
    helper skips it (it cannot be ranked), and the work-queue item builder keeps
    a stale/unassessed dimension but prints ``n/a`` instead of borrowing the
    lenient score or formatting ``None``. Pre-fix, ``float(None)`` raised
    ``TypeError`` out of ``build_subjective_items`` and out of `next`'s render.
    """
    for corrupt in ("x", 500, float("nan"), -5):
        state = _subjective_state(2)
        state["dimension_scores"][_SUBJECTIVE]["strict"] = corrupt

        low = _low_subjective_dimensions(state, state["dimension_scores"], threshold=85.0)
        assert low == [], corrupt

        state["dimension_scores"][_SUBJECTIVE]["stale"] = True
        items = build_subjective_items(state, {}, threshold=85.0)
        assert items, corrupt
        assert items[0]["detail"]["strict_score"] is None, corrupt
        assert "(n/a%)" in items[0]["summary"], corrupt
        # The corrupt strict must not be classified as under-target: the old
        # ``strict_val is None or strict_val < threshold`` rule tagged it so.
        assert "below target" not in items[0]["summary"], corrupt


def test_absent_subjective_count_is_not_evidence_of_open_issues() -> None:
    """An entry with no ``failing`` key keeps the rerun path.

    ``subjective_at_target_dimensions`` builds rows from ``name``/``score``/
    ``cli_keys`` alone, and ``review import`` prints their rerun command. An
    absent key means the caller supplied no count — unlike a present-but-corrupt
    count, which must never be read as zero.
    """
    partial = [{"cli_keys": ["naming_quality", "logic_clarity"]}]
    assert (
        "review --prepare --force-review-rerun --dimensions naming_quality,logic_clarity"
        in subjective_rerun_command(partial)
    )

    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        corrupt = [{"cli_keys": ["naming_quality"], "failing": malformed}]
        assert (
            subjective_rerun_command(corrupt)
            == "`amussis show review --status open`"
        ), malformed


def _leverage_dimension(detector_failing: object = 6, **overrides: object) -> dict:
    """A carried File health dimension: ``failing`` dropped, detectors copied."""
    dim: dict = {
        "score": 40.0,
        "strict": 40.0,
        "checks": 10,
        "status": "carried_forward",
        "carried_forward": True,
        "detectors": {
            "structural": {
                "potential": 10,
                "failing": detector_failing,
                "weighted_failures": 6.0,
            }
        },
    }
    dim.update(overrides)
    return dim


def _leverage_headline(dim: dict) -> tuple[list, str | None]:
    state = empty_state()
    state["dimension_scores"] = {"File health": dim}
    state["potentials"] = {"python": {"structural": 10}}
    analysis = _analyze_dimensions(state["dimension_scores"], [], state)
    headline = compute_headline(
        "middle_grind",
        analysis,
        {"wontfix_count": 0, "overall_gap": 0.0},
        None,
        None,
        40.0,
        40.0,
        {"open": 0},
        [],
    )
    return analysis["lowest_dimensions"], headline


def test_leverage_headline_never_claims_zero_items_it_did_not_measure() -> None:
    """``_lowest_dimensions`` fabricated ``failing: 0`` for a carried dimension.

    The carried payload drops ``failing``, so the entry reported no items while
    ``_dominant_detector_impact`` — which reads the per-detector count the
    payload preserves — estimated +60.0 pts. The user was told that fixing zero
    items gains sixty points.
    """
    lowest, headline = _leverage_headline(_leverage_dimension())
    assert lowest[0]["failing"] is None
    assert lowest[0]["impact"] == 60.0
    assert headline == "File health is your biggest lever: +60.0 pts"

    for malformed in (None, "abc", float("nan"), float("inf"), -3, True):
        lowest, headline = _leverage_headline(_leverage_dimension(failing=malformed))
        assert lowest[0]["failing"] is None, malformed
        assert headline == "File health is your biggest lever: +60.0 pts"

    # A readable count is still reported, and a large one keeps every digit.
    for count in (0, 6, 2**53 + 1):
        lowest, headline = _leverage_headline(_leverage_dimension(failing=count))
        assert lowest[0]["failing"] == count
        assert headline == (
            f"File health is your biggest lever: {count} items → +60.0 pts"
        )


def test_unreadable_detector_count_yields_no_estimate_not_a_clean_detector() -> None:
    """An unreadable per-detector count leaves the estimate unsized, not zero.

    This path is behaviour-preserving (a fabricated ``0`` and a skip both leave
    ``impact`` at 0.0), so it is a guard rather than a regression proof: it pins
    the honest reading of "cannot size the fix" and that the dimension's own
    readable count is still reported.
    """
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True):
        lowest, headline = _leverage_headline(
            _leverage_dimension(detector_failing=malformed, failing=6)
        )
        assert lowest[0]["failing"] == 6, malformed
        assert lowest[0]["impact"] == 0.0, malformed
        assert "biggest lever" not in (headline or "")
        assert "0 items" not in (headline or "")

    lowest, _ = _leverage_headline(_leverage_dimension(6, failing=6))
    assert lowest[0]["impact"] == 60.0


def _dimension_analysis(strict: object, score: object) -> tuple[dict, dict]:
    """Run the real analysis chain over one persisted dimension."""
    state = empty_state()
    state["dimension_scores"] = {
        "Code quality": {
            "strict": strict,
            "score": score,
            "checks": 10,
            "detectors": {
                "structural": {"potential": 10, "failing": 6, "weighted_failures": 6.0}
            },
        }
    }
    state["potentials"] = {"python": {"structural": 10}}
    return (
        _analyze_dimensions(state["dimension_scores"], [], state),
        _analyze_debt(state["dimension_scores"], {}, []),
    )


def test_an_out_of_domain_dimension_score_never_becomes_a_percentage_claim() -> None:
    """``dimension_scores[*].strict`` is persisted and read as a percentage.

    ``_lowest_dimensions`` used ``coerce_number``, so ``strict: -5`` passed and
    ranked *first* — a negative score is the lowest score — and the headline
    printed ``Code quality (-5.0%) needs attention``. The same value made the
    debt analysis report a 45-point gap from a 40% dimension. ``score: 500``
    did the same from the lenient side. Both fields are percentages, so both
    take the 0-100 domain rule: outside it the value is absent, not clamped.
    """
    history = [{"lang": "python", "strict_score": 95.0, "overall_score": 95.0}] * 3
    for strict in (-5, -0.1, 100.1, 500, float("nan"), float("inf"), "x", None, True):
        analysis, debt = _dimension_analysis(strict, 40.0)
        assert analysis["lowest_dimensions"] == [], strict
        assert analysis["biggest_gap_dimensions"] == [], strict
        assert analysis["stagnant_dimensions"] == [], strict
        assert debt["worst_dimension"] is None, strict
        assert debt["worst_gap"] == 0.0, strict
        assert (
            compute_headline(
                "middle_grind",
                analysis,
                {"wontfix_count": 0, "overall_gap": 0.0},
                None,
                None,
                95.0,
                95.0,
                {"open": 3},
                history,
            )
            == "3 issues open. Run `amussis next` for the highest-priority item."
        ), strict

    # The lenient side is a percentage too.
    analysis, debt = _dimension_analysis(40.0, 500)
    assert analysis["biggest_gap_dimensions"] == []
    assert debt["worst_dimension"] is None
    assert [entry["strict"] for entry in analysis["lowest_dimensions"]] == [40.0]

    # In-domain values still rank, including the real boundaries.
    for strict in (0.0, 40.0, 99.9):
        analysis, debt = _dimension_analysis(strict, 40.0)
        assert [entry["strict"] for entry in analysis["lowest_dimensions"]] == [strict]
        # The debt gap is lenient - strict, and only a positive gap names a
        # worst dimension: 40 - 0 is the only one here.
        assert debt["worst_gap"] == (round(40.0 - strict, 1) if strict < 40.0 else 0.0)
        assert debt["worst_dimension"] == ("Code quality" if strict < 40.0 else None)

    # Exactly 100 is not "lowest": a perfect dimension is not a problem.
    analysis, _ = _dimension_analysis(100.0, 40.0)
    assert analysis["lowest_dimensions"] == []


def _queue_item(count: object) -> dict:
    detail: dict = {} if count is ... else {"count": count}
    return {
        "id": "unused::a.py::x",
        "detector": "unused",
        "status": "open",
        "tier": 1,
        "confidence": "high",
        "summary": "unused import",
        "file": "a.py",
        "detail": detail,
    }


def test_a_corrupt_queue_count_cannot_take_down_the_work_queue() -> None:
    """``detail.count`` is persisted input, and it killed every queue build.

    ``_natural_sort_key`` did ``-int(detail.get("count", 0) or 0)``, so a string
    raised ``ValueError``, ``NaN`` raised ``ValueError`` and ``inf`` raised
    ``OverflowError`` inside ``items.sort()`` — the whole ``next`` command. A
    negative count ranked as if it had that many items. Observed through the
    real CLI: ``next --explain`` exited 1.
    """
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        item = _queue_item(malformed)
        # Ordering still works, and an unreadable count sorts as "no count".
        assert item_sort_key(item) == item_sort_key(_queue_item(...)), malformed

        explain = item_explain(item)
        assert explain["count"] is None, malformed

    # A readable count is still reported, and a large one keeps every digit.
    for count in (0, 1, 2**53 + 1):
        assert item_explain(_queue_item(count))["count"] == count
        # The sort key is ``(group, _RANK_ISSUE, -impact, confidence, -review_weight,
        # -count, id)``; the count tiebreak is the sixth element.
        assert item_sort_key(_queue_item(count))[5] == -count


def test_a_corrupt_queue_count_does_not_raise_in_the_queue_builder() -> None:
    """The end-to-end path ``next`` uses: ``build_work_queue(explain=True)``."""
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        state = empty_state()
        state["work_items"] = {"i0": _queue_item(malformed)}
        result = build_work_queue(state, options=QueueBuildOptions(explain=True))
        assert result["items"], malformed
        assert result["items"][0]["explain"]["count"] is None, malformed


def _render_explain(item: dict) -> None:
    render_scoring_mod.render_item_explain(
        item,
        item["detail"],
        "high",
        {},
        colorize_fn=lambda text, _style=None: text,
        get_dimension_for_detector_fn=lambda _detector, _dims: (None, None),
    )


def test_explain_renders_an_unknown_count_as_na(capsys) -> None:
    """``--explain`` printed the fabricated count, or raised building it."""
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        _render_explain(_queue_item(malformed))
        out = capsys.readouterr().out
        assert "count=n/a" in out, malformed
        assert "count=0" not in out, malformed

    _render_explain(_queue_item(2))
    assert "count=2" in capsys.readouterr().out

    _render_explain(_queue_item(2**53 + 1))
    assert "count=9007199254740993" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Model-authored and persisted counts that reached bare ``int()``/``float()``
# ---------------------------------------------------------------------------


def test_an_unreadable_assessment_score_cannot_kill_rescoring() -> None:
    """``scan`` rescored a persisted assessment with ``float(assessment["score"])``.

    ``subjective_assessments`` is persisted and, for a review import, written by
    the model. ``null`` raised ``TypeError`` and ``"abc"`` raised ``ValueError``
    out of ``scan``'s rescoring (observed: exit 1). ``NaN``/``inf`` were worse
    than a crash — ``min(100.0, float(...))`` turned them into a **perfect
    100.0**, the one score nobody investigates.
    """
    for malformed in (None, "abc", float("nan"), float("inf"), -3, 101, True, {}, []):
        assert _compute_dimension_score({"score": malformed}, True) == (0.0, 0.0, 0.0), malformed

    assert _compute_dimension_score({"score": 85.5}, True) == (85.5, 0.855, 85.5)
    assert _compute_dimension_score({"score": "85"}, True) == (85.0, 0.85, 85.0)
    assert _compute_dimension_score({"score": 0}, True) == (0.0, 0.0, 0.0)
    assert _compute_dimension_score(None, True) == (0.0, 0.0, 0.0)



def test_a_corrupt_import_policy_count_does_not_break_the_policy() -> None:
    """The review-import policy arrives as CLI/file JSON; ``int()`` raised on it."""
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        model = AssessmentImportPolicyModel.from_mapping({"assessment_count": malformed})
        assert model.assessment_count == 0, malformed

    assert AssessmentImportPolicyModel.from_mapping(
        {"assessment_count": 7}
    ).assessment_count == 7
    assert AssessmentImportPolicyModel.from_mapping(
        {"assessment_count": "7"}
    ).assessment_count == 7
    assert AssessmentImportPolicyModel.from_mapping({}).assessment_count == 0


def test_rework_loop_detection_tolerates_an_unreadable_reopen_count() -> None:
    """The exported helper's own contract, not a reachable CLI path.

    ``rework_loop_detection`` accepts a bare ``work_items`` mapping and did
    ``int(issue.get("reopen_count", 0) or 0)``, so ``"abc"``/``NaN`` raised
    ``ValueError`` and ``inf`` raised ``OverflowError``. Every caller in the
    engine passes door-normalized state (``_state/schema`` runs
    ``_as_non_negative_int`` over ``reopen_count``), so this is
    defence-in-depth for a helper that is exported and documents no
    precondition — the reachable half of this defect class is
    ``issue_count`` below.
    """
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        item = {
            "status": "open",
            "detector": "review",
            "detail": {"dimension": "naming_quality"},
            "reopen_count": malformed,
        }
        assert rework_loop_detection({"i1": item}) == [], malformed

    item = {
        "status": "open",
        "detector": "review",
        "detail": {"dimension": "naming_quality"},
        "reopen_count": 2,
    }
    loops = rework_loop_detection({"i1": item})
    assert [(loop.dimension, loop.reopen_count) for loop in loops] == [("Naming quality", 2)]


def test_a_corrupt_progression_cluster_count_cannot_kill_the_summary() -> None:
    """``payload.cluster_summaries[].issue_count`` is persisted progression data."""
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        events = [
            {
                "event_type": "triage_complete",
                "timestamp": "t",
                "payload": {"cluster_summaries": [{"name": "c", "issue_count": malformed}]},
            }
        ]
        summaries = completed_cluster_summary_from_progression(events)
        assert [summary.issue_count for summary in summaries] == [0], malformed

    events = [
        {
            "event_type": "triage_complete",
            "timestamp": "t",
            "payload": {"cluster_summaries": [{"name": "c", "issue_count": 3}]},
        }
    ]
    assert [s.issue_count for s in completed_cluster_summary_from_progression(events)] == [3]


def test_a_corrupt_ignore_integrity_block_cannot_kill_a_read_only_command() -> None:
    """``ignore_integrity`` is a declared numeric block the loader never checked.

    Three reporting surfaces read it with a bare ``int()``/``float()``:
    ``compute_risk_flags``, ``_ignore_suppression_reminder`` and
    ``_scorecard_ignore_warning``. A persisted ``"ignored": "abc"`` exited 1 out
    of ``status`` and ``next``, ``NaN``/``Infinity`` raised ``ValueError``/
    ``OverflowError``, a negative count passed through, and a non-object block
    raised ``AttributeError`` on ``.get``. The state door now normalizes it once.
    """
    for malformed in (
        None,
        [],
        5,
        "x",
        {"ignored": "abc"},
        {"ignored": float("nan")},
        {"ignored": float("inf")},
        {"ignored": -3},
        {"suppressed_pct": "abc"},
        {"suppressed_pct": float("nan")},
        {"suppressed_pct": float("inf")},
        {"suppressed_pct": -5.0},
        {"ignore_patterns": "abc"},
        {"raw_issues": "abc"},
    ):
        state: dict = {"ignore_integrity": malformed}
        ensure_state_defaults(state)
        assert state["ignore_integrity"] == {
            "ignored": 0,
            "ignore_patterns": 0,
            "raw_issues": 0,
            "suppressed_pct": 0.0,
        }, malformed
        assert compute_risk_flags(state, {}) == [], malformed
        assert _ignore_suppression_reminder(state) == [], malformed
        assert _scorecard_ignore_warning(state) is None, malformed

    state = {"ignore_integrity": {"ignored": "12", "suppressed_pct": "20"}}
    ensure_state_defaults(state)
    assert state["ignore_integrity"]["ignored"] == 12
    assert state["ignore_integrity"]["suppressed_pct"] == 20.0
    assert _scorecard_ignore_warning(state) == (
        "Ignore suppression is 20% (moderate) across 12 issues."
    )
    assert [flag["type"] for flag in compute_risk_flags(state, {})] == []


def test_a_corrupt_triage_stage_count_cannot_block_a_confirmation() -> None:
    """``triage_stages`` is persisted plan data, and the counts were cast raw.

    ``_validate_observe_stage`` compared and divided the value before casting
    (``None``/``"abc"``/``{}`` raised ``TypeError``), and ``_validate_reflect_stage``
    did ``int(...)`` (``ValueError``/``OverflowError``). Both run from
    ``plan triage --confirm <stage>``, so a corrupt count in ``plan.json``
    stopped the user confirming work they had actually done.
    """
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        observe = {
            "observe": {
                "issue_count": malformed,
                "cited_ids": ["a"],
                "report": "x" * 200,
            }
        }
        assert _validate_observe_stage(stages=observe, triage_input=None) == (True, None), malformed

        reflect = {
            "reflect": {
                "issue_count": malformed,
                "cited_ids": ["a"],
                "missing_issue_ids": [],
                "duplicate_issue_ids": [],
                "report": "x" * 200,
            }
        }
        assert _validate_reflect_stage(reflect) == (True, None), malformed

    # The gates still bite on a real count.
    assert _validate_observe_stage(
        stages={
            "observe": {"issue_count": 30, "cited_ids": ["a"], "report": "x" * 200}
        },
        triage_input=None,
    )[0] is False
    assert _validate_reflect_stage(
        {
            "reflect": {
                "issue_count": 3,
                "cited_ids": ["a"],
                "missing_issue_ids": [],
                "duplicate_issue_ids": [],
                "report": "x" * 200,
            }
        }
    )[0] is False


def test_a_corrupt_checks_count_cannot_break_the_import_badge_refresh() -> None:
    """``dimension_scores[*].checks`` is persisted and ``review --import`` read it raw.

    ``_has_refreshable_scorecard_context`` gates the scorecard badge refresh, so
    ``"abc"``/``NaN``/``inf`` raised out of the import command.
    """
    for malformed in (None, "abc", float("nan"), float("inf"), -3, True, {}, []):
        state = {
            "last_scan": "2026-01-01",
            "dimension_scores": {
                "logic": {"checks": malformed, "detectors": {"d": {}}}
            },
        }
        assert _has_refreshable_scorecard_context(state) is False, malformed

    assert _has_refreshable_scorecard_context(
        {
            "last_scan": "2026-01-01",
            "dimension_scores": {"logic": {"checks": 3, "detectors": {"d": {}}}},
        }
    ) is True


def test_a_missing_live_score_cannot_crash_the_maintenance_headline() -> None:
    """``detect_phase`` reaches "maintenance" from scan history alone.

    ``compute_narrative`` hands ``compute_headline`` the *live* strict score,
    but ``detect_phase`` falls back to the last history entry when that score is
    absent or corrupt. A state whose ``strict_score`` was missing, null, a
    string or out of domain therefore arrived at the maintenance branch with
    ``None``, and ``f"Strict {strict_score:.1f}/100"`` raised:

        TypeError: unsupported format string passed to NoneType.__format__

    which aborted the whole ``status`` command with a bare traceback. Without a
    number there is no maintenance claim to make, so the headline is absent.
    """
    history = [
        {"lang": "python", "strict_score": 95.0, "overall_score": 95.0},
        {"lang": "python", "strict_score": 95.0, "overall_score": 95.0},
    ]
    # The reachability precondition: the phase needs no live score to say this.
    assert detect_phase(history, None) == "maintenance"

    unreadable = [None, 500, "x", float("nan"), float("inf"), -1, True, {}, []]
    for stored in unreadable:
        state = empty_state()
        state["strict_score"] = stored
        live = get_strict_score(state)
        assert live is None, stored
        assert (
            compute_headline(
                "maintenance",
                {},
                {"wontfix_count": 0, "overall_gap": 0.0},
                None,
                None,
                live,
                None,
                {"open": 0},
                history,
            )
            is None
        ), stored

    # An absent key is the same answer, and the key really is absent.
    state = empty_state()
    state.pop("strict_score")
    assert get_strict_score(state) is None
    assert (
        compute_headline(
            "maintenance",
            {},
            {"wontfix_count": 0, "overall_gap": 0.0},
            None,
            None,
            None,
            None,
            {"open": 0},
            history,
        )
        is None
    )

    # A readable score still produces the maintenance line, unchanged.
    assert compute_headline(
        "maintenance",
        {},
        {"wontfix_count": 0, "overall_gap": 0.0},
        None,
        None,
        96.0,
        96.0,
        {"open": 0},
        history,
    ) == "Strict 96.0/100 \u2014 maintenance mode. Watch for regressions."


def _score_claim_state(*, scanned: bool = True, strict: object = ...) -> dict:
    """A state with an explicit scan-existence answer and one strict value."""
    state = empty_state()
    if scanned:
        state["last_scan"] = "2026-11-20T00:00:00"
        state["scan_metadata"] = {"source": "scan"}
        state["scan_count"] = 3
    if strict is ...:
        state["strict_score"] = 40.0
    elif strict is _ABSENT:
        state.pop("strict_score", None)
    else:
        state["strict_score"] = strict
    return state


_ABSENT = object()

_PLAN = {
    "queue_order": ["workflow::score-checkpoint", "workflow::communicate-score"],
    "plan_start_scores": {"strict": 40.0},
}


def test_a_workflow_score_item_never_claims_a_score_no_scan_measured() -> None:
    """Both builders turned "no readable score" into a confident zero.

    ``strict = snapshot.strict if snapshot.strict is not None else 0.0`` then
    formatted it and subtracted the plan start from it, so a state with
    ``strict_score: 500`` printed::

        Score checkpoint: strict 0.0/100 (-40.0)

    — a 40-point collapse that never happened — while ``status`` on the same
    state refused with "No scans yet. Run: amussis scan". ``empty_state()``
    stores ``strict_score: 0``, so a never-scanned state did the same without
    any corruption at all.

    The score is a scan metric, so the item takes the same predicate ``status``
    uses: no metrics, no number. A real scan that measured a genuine zero keeps
    its zero, and that is the case that proves this is not over-correction.
    """
    unreadable = [
        ("absent", _score_claim_state(strict=_ABSENT)),
        ("null", _score_claim_state(strict=None)),
        ("out of domain", _score_claim_state(strict=500)),
        ("string", _score_claim_state(strict="x")),
        ("nan", _score_claim_state(strict=float("nan"))),
        ("never scanned", _score_claim_state(scanned=False, strict=0)),
        ("never scanned, absent", _score_claim_state(scanned=False, strict=_ABSENT)),
    ]
    for label, state in unreadable:
        checkpoint = build_score_checkpoint_item(_PLAN, state)
        communicate = build_communicate_score_item(_PLAN, state)
        assert checkpoint is not None and communicate is not None, label
        for item in (checkpoint, communicate):
            assert "strict score unavailable" in item["summary"], label
            assert "/100" not in item["summary"], label
            assert item["detail"]["strict"] is None, label
            assert item["detail"]["delta"] is None, label

    # A real scan that measured zero is information, not an absence.
    real_zero = build_score_checkpoint_item(_PLAN, _score_claim_state(strict=0))
    assert real_zero is not None
    assert real_zero["summary"] == "Score checkpoint: strict 0.0/100 (-40.0)"
    assert real_zero["detail"]["strict"] == 0.0
    assert real_zero["detail"]["delta"] == -40.0

    # And a healthy score is unchanged.
    healthy = build_communicate_score_item(_PLAN, _score_claim_state(strict=72.0))
    assert healthy is not None
    assert healthy["summary"] == (
        "Communicate updated score to user: strict 72.0/100 (+32.0)"
    )


def test_a_corrupt_plan_start_block_cannot_crash_the_score_items() -> None:
    """``plan.json`` is persisted input and the delta subtracted it raw.

    ``(plan.get("plan_start_scores") or {}).get("strict")`` raised
    ``AttributeError`` when the block was a list or a string, and the value
    ``"x"``/``[]`` raised ``TypeError`` out of ``strict - plan_start`` — the
    whole ``next`` command. ``NaN`` printed ``(nan)``. An unreadable plan start
    is not a delta of zero: it is no delta.
    """
    state = _score_claim_state(strict=72.0)
    for block in ("x", [1, 2], None, 3.5, {"strict": "x"}, {"strict": None}):
        plan = {
            "queue_order": ["workflow::score-checkpoint", "workflow::communicate-score"],
            "plan_start_scores": block,
            "previous_plan_start_scores": block,
        }
        checkpoint = build_score_checkpoint_item(plan, state)
        communicate = build_communicate_score_item(plan, state)
        assert checkpoint is not None and communicate is not None, block
        for item in (checkpoint, communicate):
            assert item["summary"].endswith("strict 72.0/100"), block
            assert "nan" not in item["summary"], block
            assert item["detail"]["delta"] is None, block

    for value in (float("nan"), float("inf"), 500, -1, True, [], {}):
        plan = {
            "queue_order": ["workflow::score-checkpoint"],
            "plan_start_scores": {"strict": value},
        }
        checkpoint = build_score_checkpoint_item(plan, state)
        assert checkpoint is not None
        assert checkpoint["summary"] == "Score checkpoint: strict 72.0/100", value
        assert checkpoint["detail"]["plan_start_strict"] is None, value

    # A readable plan start still yields a real delta, sign included.
    for start, expected in ((40.0, " (+32.0)"), (100.0, " (-28.0)"), (72.0, "")):
        plan = {
            "queue_order": ["workflow::score-checkpoint"],
            "plan_start_scores": {"strict": start},
        }
        checkpoint = build_score_checkpoint_item(plan, state)
        assert checkpoint is not None
        assert checkpoint["summary"] == (
            f"Score checkpoint: strict 72.0/100{expected}"
        ), start

def test_display_delta_is_measured_between_the_displayed_values():
    """A delta must agree with the two numbers printed either side of it.

    Computed from raw floats, 99.96 -> 99.94 prints ``overall 99.9/100
    (-0.1)``: the reader sees two identical numbers and a regression that is
    not there. Derived from the displayed values the step is silent, while a
    real 99.9 -> 99.5 still reports its full -0.4.
    """
    assert display_delta(99.96, 99.94) == 0.0
    assert display_delta(99.94, 99.96) == 0.0
    assert display_delta(99.99, 99.96) == 0.0
    assert display_delta(99.5, 99.9) == -0.4
    assert display_delta(70.0, None) == 0.0
    # The 100 floor still applies on both sides of the subtraction.
    assert display_delta(100.0, 99.96) == 0.1


def test_score_delta_formatting_stays_silent_when_nothing_changed():
    assert format_score_delta(99.96, 99.94) == ("", "dim")
    assert format_score_delta(99.5, 99.9)[0] == " (-0.4)"
    assert format_score_delta(99.9, None) == ("", "dim")
