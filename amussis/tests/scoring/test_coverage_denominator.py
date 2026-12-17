"""Synthesized ``test_coverage`` denominators use the constant lower bound.

``test_coverage`` is both ``file_based`` and ``use_loc_weight``. Its real
potential is ``round(sum(min(sqrt(loc), 50)) over scorable files)``
(``detectors/test_coverage/discovery.py::_discover_scorable_and_tests``) and
the numerator charges each finding that file's loc weight. With no measured
denominator, synthesis now substitutes the constant lower-bound denominator of
1 for every detector class, loc-weighted ones included, while keeping that
loc-weighted numerator unchanged.

The loc-weight gate still abstains when every counted finding charges zero: a
``runtime_entrypoint_no_direct_tests`` finding can carry ``loc_weight: 0.0`` yet
real LOC, and a zero-failure numerator over any positive denominator would read
100% while a real issue is open. The tests below pin both halves: constant 1 for
positive loc-weighted findings, and abstention when every finding charges zero.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from amussis.engine._scoring.detection import detector_stats_by_mode
from amussis.engine._scoring.state_integration import (
    _synthesize_denominators,
    recompute_stats,
)
from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.zones import FileZoneMap, ZoneRule, Zone
from amussis.engine.detectors.test_coverage.detector import detect_test_coverage

_SIBLING_POTENTIAL = {"dupes": 10}


def _item(
    item_id: str,
    *,
    file: str,
    loc_weight: float,
    loc: float | None,
    confidence: str = "high",
    kind: str = "untested_module",
    status: str = "open",
) -> dict:
    detail: dict = {"kind": kind, "loc_weight": loc_weight}
    if loc is not None:
        detail["loc"] = loc
    return {
        "id": item_id,
        "detector": "test_coverage",
        "status": status,
        "confidence": confidence,
        "file": file,
        "zone": "production",
        "tier": 3,
        "summary": "s",
        "detail": detail,
    }


def _scored(items: tuple[dict, ...]) -> dict:
    """Run the real recompute path with a sibling denominator present."""
    state = empty_state()
    state["potentials"] = {"python": dict(_SIBLING_POTENTIAL)}
    state["work_items"] = {item["id"]: item for item in items}
    recompute_stats(state)
    return state


def _test_health(state: dict) -> dict | None:
    return (state.get("dimension_scores") or {}).get("Test health")


def _write(tmp_path, relpath: str, lines: int) -> str:
    path = tmp_path / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"line {i}" for i in range(lines)) + "\n")
    return str(path)

def _write_module(tmp_path, relpath: str, lines: int) -> str:
    """Write a Python module with real logic (the hook rejects bare comments)."""
    path = tmp_path / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"line {i}" for i in range(lines)) + "\n"
    body = body.replace("line 0\nline 1\n", "def run():\n    pass\n")
    path.write_text(body)
    return str(path)


def _zone_map(files: list[str]) -> FileZoneMap:
    return FileZoneMap(files, [ZoneRule(Zone.TEST, ["test_", ".test."])])


def test_synthesized_denominator_is_constant_one_not_loc_weight():
    """One 400-LOC untested module synthesizes the constant lower bound ``1``."""
    merged, synthesized = _synthesize_denominators(
        {}, {"a": _item("a", file="a.py", loc_weight=20.0, loc=400)}
    )
    assert merged == {"test_coverage": 1}
    assert synthesized == {"test_coverage": 1}


def test_synthesized_denominator_stays_one_across_files():
    """The constant lower bound does not grow with the files or loc weights."""
    issues = {
        "a": _item("a", file="a.py", loc_weight=20.0, loc=400),
        "b": _item("b", file="main.py", loc_weight=10.0, loc=100),
    }
    merged, synthesized = _synthesize_denominators({}, issues)
    assert merged == {"test_coverage": 1}
    assert synthesized == {"test_coverage": 1}


def test_loc_weight_denominator_prefers_detail_loc_over_persisted_weight():
    """``detail.loc`` is the file's real LOC; ``loc_weight`` is only a fallback."""
    from amussis.engine._scoring.detection import _issue_weight, _loc_file_weight
    assert _loc_file_weight({"loc": 400, "loc_weight": 0.0}) == pytest.approx(20.0)
    assert _loc_file_weight({"loc": 0, "loc_weight": 7.0}) == pytest.approx(7.0)
    assert _loc_file_weight({"loc": 0}) == 1.0
    assert _loc_file_weight({"loc_weight": 15.0}) == pytest.approx(15.0)
    assert _loc_file_weight({"loc_weight": 0.0}) == 0.0
    assert _loc_file_weight({}) == 1.0
    assert _issue_weight(
        {"detail": {"loc": 400, "loc_weight": 0.0}}, use_loc_weight=True
    ) == pytest.approx(20.0)


def test_runtime_entrypoint_with_zero_loc_weight_is_not_100_percent():
    """The serious bug: ``loc_weight: 0.0`` on a real LOC must not free-pass."""
    state = _scored(
        (_item("a", file="main.py", loc_weight=0.0, loc=400, kind="runtime_entrypoint_no_direct_tests"),)
    )
    health = _test_health(state)
    assert health is not None
    assert health["score"] < 100.0
    assert health["failing"] == 1
    assert health["checks"] == 1


def test_open_finding_never_yields_a_perfect_dimension():
    """Every synthesis path with an open, weighted finding stays below 100%."""
    fixtures = (
        (_item("a", file="a.py", loc_weight=20.0, loc=400),),
        (
            _item("a", file="a.py", loc_weight=20.0, loc=400),
            _item("b", file="main.py", loc_weight=0.0, loc=100, kind="runtime_entrypoint_no_direct_tests"),
        ),
        (
            _item("a", file="a.py", loc_weight=5.0, loc=400),
            _item("b", file="a.py", loc_weight=5.0, loc=400),
        ),
        (
            _item("a", file="a.py", loc_weight=0.0, loc=None, kind="runtime_entrypoint_no_direct_tests"),
            _item("b", file="a.py", loc_weight=20.0, loc=400),
        ),
        (
            _item("a", file="a.py", loc_weight=20.0, loc=400),
            _item("b", file="a.py", loc_weight=0.0, loc=None, kind="runtime_entrypoint_no_direct_tests"),
        ),
    )
    for items in fixtures:
        health = _test_health(_scored(items))
        assert health is not None
        assert health["score"] < 100.0
        assert health["failing"] >= 1


def test_entrypoint_only_repo_real_detector_is_below_100_percent(tmp_path):
    """End to end: the real detector's entrypoint finding carries real weight."""
    prod = _write(tmp_path, "supabase/functions/stripe/index.ts", 40)
    issues, potential = detect_test_coverage({}, _zone_map([prod]), "typescript")
    assert potential > 0
    assert len(issues) == 1
    assert issues[0]["detail"]["kind"] == "runtime_entrypoint_no_direct_tests"
    assert issues[0]["detail"]["loc_weight"] == pytest.approx(min(math.sqrt(40), 50))
    scored = {
        str(i): {
            **issue,
            "detector": "test_coverage",
            "status": "open",
            "zone": "production",
        }
        for i, issue in enumerate(issues)
    }
    pass_rate, failing, weighted = detector_stats_by_mode(
        "test_coverage", scored, potential
    )["lenient"]
    assert failing == 1
    assert pass_rate < 1.0

def test_real_untested_modules_synthesized_denominator_is_constant_one(tmp_path):
    """Real detector fixture: 400-LOC + 100-LOC untested modules, no tests.

    The real potential is ``round(sqrt(400) + sqrt(100)) == 30``. With that
    potential absent (legacy state / skipped phase), the synthesized
    denominator is the constant lower bound of 1, not 30 loc-weight units or
    2 files. The loc-weighted numerator still charges all 30 units, so the
    score floors at 0.
    """
    big = _write_module(tmp_path, "big.py", 400)
    small = _write_module(tmp_path, "small.py", 100)
    findings, potential = detect_test_coverage({}, _zone_map([big, small]), "python")
    assert potential == 30
    assert len(findings) == 2
    state = empty_state()
    state["potentials"] = {"python": dict(_SIBLING_POTENTIAL)}
    state["work_items"] = {
        str(i): {
            **finding,
            "detector": "test_coverage",
            "status": "open",
            "zone": "production",
            "tier": 3,
            "summary": "s",
        }
        for i, finding in enumerate(findings)
    }
    recompute_stats(state)
    health = _test_health(state)
    assert health is not None
    assert health["checks"] == 1
    assert health["failing"] == 2
    assert health["score"] == 0.0


def test_zero_scorable_files_reports_no_findings_and_no_potential():
    """An empty repo measures nothing: no findings, potential 0."""
    issues, potential = detect_test_coverage({}, _zone_map([]), "python")
    assert issues == []
    assert potential == 0


def test_single_file_denominator_is_constant_one():
    """A single scorable file's synthesized denominator is the constant 1."""
    merged, _ = _synthesize_denominators(
        {}, {"a": _item("a", file="a.py", loc_weight=5.0, loc=25)}
    )
    assert merged == {"test_coverage": 1}


def test_all_zero_weight_findings_abstain_instead_of_perfect():
    """Findings that charge nothing cannot support a fabricated 100% either.

    A finding with no ``loc`` and ``loc_weight: 0.0`` contributes nothing to the
    numerator; synthesizing a positive denominator from it could only fabricate a
    perfect score. The honest read is *unscored*, so the
    dimension stays absent rather than reporting 100.
    """
    state = _scored((_item("a", file="a.py", loc_weight=0.0, loc=None),))
    assert _test_health(state) is None
    assert state["scoring_integrity"]["unscored_detectors"] == {}
    from amussis.engine._scoring.state_integration import _loc_weight_denominator

    assert (
        _loc_weight_denominator(
            "test_coverage",
            {"a": _item("a", file="a.py", loc_weight=0.0, loc=None)},
        )
        is None
    )


def test_never_measured_dimension_is_absent_not_zero_or_perfect():
    """No denominator and no findings means the dimension is not fabricated."""
    state = empty_state()
    state["potentials"] = {"python": dict(_SIBLING_POTENTIAL)}
    state["work_items"] = {}
    recompute_stats(state)
    assert _test_health(state) is None


def test_non_loc_file_based_detector_uses_constant_one_not_file_count():
    """Other file-based detectors also use the constant lower bound of 1."""
    items = {
        item_id: {
            "id": item_id,
            "detector": "smells",
            "status": "open",
            "confidence": "high",
            "file": f"{item_id}.py",
            "zone": "production",
            "tier": 2,
            "summary": "s",
        }
        for item_id in ("a", "b")
    }
    merged, synthesized = _synthesize_denominators({}, items)
    assert merged == {"smells": 1}
    assert synthesized == {"smells": 1}


def test_supplied_potential_is_never_overwritten_by_synthesis():
    """A detector that reported its own denominator keeps it."""
    merged, synthesized = _synthesize_denominators(
        {"test_coverage": 999},
        {"a": _item("a", file="a.py", loc_weight=20.0, loc=400)},
    )
    assert merged["test_coverage"] == 999
    assert synthesized == {}

def test_explicit_zero_potential_is_synthesized_not_treated_as_measured():
    """A persisted ``0`` potential means "no denominator", not "measured clean".

    ``merge_potentials`` preserves zeros, so a real scan can carry
    ``test_coverage: 0`` while old findings are still open. The synthesis must
    replace it, or the finding disappears.
    """
    state = empty_state()
    state["potentials"] = {"python": {"test_coverage": 0}}
    state["work_items"] = {
        "a": _item("a", file="a.py", loc_weight=20.0, loc=400)
    }
    recompute_stats(state)
    health = _test_health(state)
    assert health is not None
    assert health["checks"] == 1
    assert health["score"] < 100.0


def test_positive_sub_unit_loc_weight_synthesizes_constant_one():
    """Sub-unit positive weights still synthesize the constant lower bound.

    Two files with ``loc_weight: 0.4`` and no ``loc`` sum to ``0.8``: a
    positive loc-weighted failure, so the gate accepts it and the synthesized
    denominator is the constant 1 rather than abstaining or using a rounded
    loc sum.
    """
    merged, _ = _synthesize_denominators(
        {},
        {
            "a": _item("a", file="a.py", loc_weight=0.4, loc=None),
            "b": _item("b", file="b.py", loc_weight=0.4, loc=None),
        },
    )
    assert merged == {"test_coverage": 1}

def test_explicit_zero_potential_with_zero_weight_finding_is_absent():
    """Explicit ``test_coverage: 0`` plus a finding that charges nothing.

    The detector is unscored, so the dimension is absent — never a fabricated
    100. Pre-fix the file-count denominator made it a perfect Test health.
    """
    state = empty_state()
    state["potentials"] = {"python": {"test_coverage": 0}}
    state["work_items"] = {
        "a": _item("a", file="a.py", loc_weight=0.0, loc=None)
    }
    recompute_stats(state)
    assert _test_health(state) is None


def _no_tests_fixture(tmp_path, n_modules: int, *, loc: int = 10):
    """``n_modules`` equal-LOC untested python modules, no test files."""
    files = [
        _write_module(tmp_path, f"pkg/mod_{i:03d}.py", loc) for i in range(n_modules)
    ]
    findings, potential = detect_test_coverage({}, _zone_map(files), "python")
    scored = {
        str(i): {
            **finding,
            "detector": "test_coverage",
            "status": "open",
            "zone": "production",
        }
        for i, finding in enumerate(findings)
    }
    return findings, potential, scored


def test_no_tests_tail_charges_its_loc_weight(tmp_path):
    """500 untested files: the 450-file tail is charged via one rollup issue.

    Pre-fix the detector emitted 50 findings while the potential held all
    500 files' weight — a repo with zero tests and every module untested
    still passed ~90% of the denominator (measured pass_rate 0.900 on this
    fixture). Post-fix one ``untested_tail_rollup`` finding charges the
    tail's summed weight once, so the score reads 0.
    """
    findings, potential, scored = _no_tests_fixture(tmp_path, 500)
    unit = math.sqrt(10)
    assert potential == round(500 * unit)

    assert len(findings) == 51
    rollups = [f for f in findings if f["detail"].get("kind") == "untested_tail_rollup"]
    assert len(rollups) == 1
    rollup = rollups[0]
    assert rollup["file"] == "."
    assert Path(rollup["detail"]["tail_anchor"]).parts[-2:] == ("pkg", "mod_050.py")
    assert rollup["detail"]["tail_file_count"] == 450
    assert rollup["detail"]["tail_loc"] == 4500
    assert "loc" not in rollup["detail"]
    assert rollup["detail"]["loc_weight"] == pytest.approx(450 * unit)

    pass_rate, failing, weighted = detector_stats_by_mode(
        "test_coverage", scored, potential
    )["lenient"]
    assert failing == 51
    assert weighted == pytest.approx(500 * unit)
    assert pass_rate == pytest.approx(0.0)


def test_no_tests_tail_synthesized_denominator_is_constant_lower_bound(tmp_path):
    """The rollup numerator stays loc-weighted; synthesis uses the constant 1."""
    findings, potential, scored = _no_tests_fixture(tmp_path, 500)
    merged, synthesized = _synthesize_denominators({}, scored)
    assert merged == {"test_coverage": 1}
    assert synthesized == {"test_coverage": 1}
    from amussis.engine._scoring.detection import _loc_file_weight

    charged = sum(_loc_file_weight(f["detail"]) for f in findings)
    assert charged == pytest.approx(potential, abs=0.5)
    pass_rate, failing, weighted = detector_stats_by_mode(
        "test_coverage", scored, merged["test_coverage"]
    )["lenient"]
    assert failing == 51
    assert weighted == pytest.approx(charged)
    assert pass_rate == pytest.approx(0.0)


def test_polyglot_rollups_share_dot_key_without_collapse():
    """Two languages' rollups on the "." key are summed, not capped at max.

    The per-file cap exists because a real file occupies one check; a rollup
    already *is* the sum over its tail files. Capping two rollups at ``max``
    would drop the smaller language's tail while the merged potential
    (``merge_potentials`` sums per-language potentials) still counts it.
    """
    issues = {
        "py": _item(
            "py", file=".", loc_weight=20.0, loc=None,
            kind="untested_tail_rollup",
        ),
        "ts": _item(
            "ts", file=".", loc_weight=30.0, loc=None,
            kind="untested_tail_rollup",
        ),
    }
    merged, synthesized = _synthesize_denominators({}, issues)
    assert merged == {"test_coverage": 1}
    assert synthesized == {"test_coverage": 1}
    pass_rate, _, weighted = detector_stats_by_mode(
        "test_coverage", issues, 50
    )["lenient"]
    assert weighted == pytest.approx(50.0)
    assert pass_rate == pytest.approx(0.0)


def test_no_tests_exactly_at_cap_emits_no_rollup(tmp_path):
    """``_MAX_NO_TESTS_ENTRIES`` files or fewer keep the per-file path only."""
    findings, potential, _ = _no_tests_fixture(tmp_path, 50)
    assert potential == round(50 * math.sqrt(10))
    assert len(findings) == 50
    assert not any(
        f["detail"].get("kind") == "untested_tail_rollup" for f in findings
    )
