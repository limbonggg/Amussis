"""Score-contract provenance: mean-bound dimensions and potential records.

Golden pins for the two-slot potential record (complete headline + scoped
evidence), arithmetic-mean dimension scoring, honest evidence (measured
checks ``M`` / coverage ``K``), and strict-first integer leading display.
Every test here constructs its inputs in memory; no scan runs.
"""

from __future__ import annotations

import copy

import pytest

from amussis.engine._scoring.detection import (
    build_score_evidence,
    complete_detector_ids,
    merge_potentials,
    normalize_potential_record,
    potential_value,
)
from amussis.engine._scoring.results.core import compute_dimension_scores
from amussis.engine._scoring.results.health import compute_health_breakdown
from amussis.engine._scoring.state_integration import (
    _synthesize_denominators,
    recompute_stats,
)
from amussis.engine._state.id_migration import (
    fold_v4_scan_scalars,
    normalize_lang_scan_entry,
)
from amussis.engine._state.merge import (
    MergeScanOptions,
    _snapshot_potentials,
    merge_scan,
)
from amussis.engine._state.schema import empty_state, migrate_state_version


def _check_issue(idx: int, detector: str, *, confidence: str = "high") -> dict:
    return {
        "id": f"{detector}-{idx}",
        "detector": detector,
        "file": f"src/{detector}{idx}.py",
        "status": "open",
        "confidence": confidence,
        "tier": 3,
        "summary": "x",
        "zone": "production",
    }


def _issues(*items: dict) -> dict:
    return {item["id"]: item for item in items}


def _record(value: int, *, complete: bool = True, scoped: dict | None = None) -> dict:
    return {
        "value": value,
        "unit": "check",
        "scope": "project" if complete else "src/sub",
        "scan": "2026-01-01T00:00:00+00:00",
        "complete": complete,
        "scoped": scoped,
    }


# --- mean-bound dimension scoring -------------------------------------


def test_tiny_detector_cannot_be_swamped_by_a_huge_clean_one():
    issues = _issues(
        _check_issue(0, "naming"),
        _check_issue(1, "naming"),
    )
    scores = compute_dimension_scores(issues, {"unused": 10000, "naming": 2})
    # Per-detector pass rates 1.0 and 0.0 mean to 50.0; pooling raw units
    # would hide the tiny detector's collapse behind the huge one's volume.
    assert scores["Code quality"]["score"] == 50.0
    assert scores["Code quality"]["checks"] == 10002


def test_heavily_defective_huge_detector_drops_the_dimension():
    issues = _issues(
        *(_check_issue(i, "unused") for i in range(500)),
        _check_issue(0, "naming"),
        _check_issue(1, "naming"),
    )
    scores = compute_dimension_scores(issues, {"unused": 10000, "naming": 2})
    # 0.95 and 0.0 pass rates mean to 47.5 -- far below a pooled 95%.
    assert scores["Code quality"]["score"] == 47.5


def test_fully_clean_dimension_may_score_100():
    scores = compute_dimension_scores({}, {"unused": 10, "naming": 10})
    assert scores["Code quality"]["score"] == 100.0


def test_tiny_sample_keeps_min_sample_dampening():
    dims = {
        "Code quality": {
            "score": 50.0,
            "checks": 20,
            "tier": 4,
            "detectors": {"unused": {"potential": 20}},
        }
    }
    entry = compute_health_breakdown(dims)["entries"][0]
    assert entry["sample_factor"] == 0.1
    assert entry["effective_weight"] == entry["configured_weight"] * 0.1


def test_unknown_evidence_dimension_gets_no_pool_weight():
    dims = {
        "Code quality": {"score": 50.0, "checks": 400, "detectors": {"unused": {"potential": 400}}},
        "File health": {"score": 100.0, "detectors": {}},
    }
    breakdown = compute_health_breakdown(dims)
    by_name = {entry["name"]: entry for entry in breakdown["entries"]}
    unknown = by_name["File health"]
    assert unknown["checks"] is None
    assert unknown["effective_weight"] == 0.0
    assert unknown["status"] == "evidence_missing"
    # The measured dimension alone decides the headline; missing evidence
    # must not pull it up to a fabricated perfect pool.
    assert breakdown["overall_score"] == 50.0


def test_measured_zero_is_distinct_from_unknown_evidence():
    dims = {
        "File health": {
            "score": 100.0,
            "checks": 0,
            "detectors": {"structural": {"potential": 0}},
        }
    }
    entry = compute_health_breakdown(dims)["entries"][0]
    assert entry["checks"] == 0.0
    assert entry["status"] == "measured_zero"
    assert entry["effective_weight"] == 0.0


# --- potential records: merge/readers ---------------------------------


def test_merge_potentials_reads_records_nested_and_flat():
    nested = {
        "python": {"unused": _record(10), "naming": _record(4, complete=False)},
        "rust": {"unused": _record(5), "logs": 3},
    }
    assert merge_potentials(nested) == {"unused": 15, "naming": 4, "logs": 3}
    flat = {"unused": _record(7), "naming": 2}
    assert merge_potentials(flat) == {"unused": 7, "naming": 2}


def test_merge_potentials_preserves_zero_and_skips_unreadable_records():
    assert merge_potentials({"python": {"unused": _record(0)}}) == {"unused": 0}
    assert merge_potentials({"python": {"unused": {"value": "x"}}}) == {}
    assert merge_potentials({"python": {"unused": "4"}}) == {"unused": 4}


def test_potential_value_and_completion_read_the_headline_only():
    scoped = {"value": 99, "unit": "check", "scope": "src/sub", "scan": "t"}
    record = _record(24, scoped=scoped)
    assert potential_value(record) == 24
    assert potential_value(24) == 24
    assert potential_value({"value": "x"}) == 0
    assert complete_detector_ids({"python": {"unused": record}}) == {"unused"}
    incomplete = _record(24, complete=False)
    assert complete_detector_ids({"python": {"unused": incomplete}}) == set()
    assert complete_detector_ids({"python": {"unused": 24}}) == set()


def test_normalize_potential_record_wraps_legacy_ints_incompletely():
    assert normalize_potential_record(9) == {
        "value": 9,
        "unit": "unknown",
        "scope": "unknown",
        "scan": None,
        "complete": False,
        "scoped": None,
    }
    record = _record(3, complete=False, scoped={"value": 1, "unit": "check", "scope": "s", "scan": None})
    assert normalize_potential_record(copy.deepcopy(record)) == record


def test_attribution_potentials_read_records_flat_and_nested():
    from amussis.engine._scoring.attribution_diff import _potentials

    assert _potentials({"unused": _record(7)}) == {"unused": 7}
    assert _potentials({"python": {"unused": _record(7), "naming": 2}}) == {
        "unused": 7,
        "naming": 2,
    }


def test_potential_snapshot_cannot_be_mutated_through_state():
    scoped = {"value": 4, "unit": "check", "scope": "src/sub", "scan": "t0"}
    state = empty_state()
    state["potentials"] = {"python": {"unused": _record(24, scoped=scoped)}}
    snapshot = _snapshot_potentials(state)  # type: ignore[arg-type]
    state["potentials"]["python"]["unused"]["scoped"]["value"] = 999
    state["potentials"]["python"]["unused"]["value"] = 999
    assert snapshot["python"]["unused"]["value"] == 24
    assert snapshot["python"]["unused"]["scoped"]["value"] == 4


# --- schema v6 migration + declared/coverage ---------------------------


def test_v6_migration_wraps_legacy_ints_as_incomplete_records():
    state = {"version": 5, "potentials": {"python": {"unused": 10}}}
    migrate_state_version(state)  # type: ignore[arg-type]
    assert state["version"] == 7
    assert "plan" in state
    assert state["potentials"] == {
        "python": {
            "unused": {
                "value": 10,
                "unit": "unknown",
                "scope": "unknown",
                "scan": None,
                "complete": False,
                "scoped": None,
            }
        }
    }


def test_v6_migration_keeps_existing_records():
    record = _record(10)
    state = {"version": 5, "potentials": {"python": {"unused": copy.deepcopy(record)}}}
    migrate_state_version(state)  # type: ignore[arg-type]
    assert state["potentials"]["python"]["unused"] == record


def test_normalize_keeps_declared_detectors_and_profile():
    entry = normalize_lang_scan_entry(
        {
            "scan_count": 2,
            "declared_detectors": ["naming", "unused", "naming", 3, ""],
            "scan_profile": "FULL",
        }
    )
    assert entry["declared_detectors"] == ["naming", "unused"]
    assert entry["scan_profile"] == "full"


def test_fold_preserves_declared_and_fabricates_nothing():
    state = {
        "lang": "python",
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_metadata": {
            "python": {
                "scan_path": None,
                "last_scan": None,
                "scan_count": 0,
                "declared_detectors": ["unused"],
            }
        },
    }
    fold_v4_scan_scalars(state)
    assert state["scan_metadata"]["python"]["declared_detectors"] == ["unused"]

    bare = {"lang": "python", "last_scan": "2026-01-01T00:00:00+00:00", "scan_metadata": {}}
    fold_v4_scan_scalars(bare)
    assert "declared_detectors" not in bare["scan_metadata"]["python"]


def test_score_evidence_measures_only_complete_headlines():
    potentials = {
        "python": {
            "unused": _record(10),
            "naming": _record(0),  # measured zero counts as coverage
            "logs": _record(4, complete=False),
        }
    }
    evidence = build_score_evidence(potentials, {"python": ["unused", "naming", "logs"]})
    assert evidence["measured_checks"] == 10
    assert evidence["by_language"]["python"]["coverage"] == 2 / 3
    assert evidence["by_language"]["python"]["measured_detectors"] == ["naming", "unused"]
    assert evidence["incomplete_detectors"] == ["logs"]


def test_score_evidence_excludes_scoring_excluded_pseudo_detectors():
    """Complete pseudo-detector records never inflate M or coverage.

    ``review`` carries a constant potential after import and
    ``stale_wontfix`` publishes zero every scan, so both can hold complete
    records; they are scoring-excluded pseudo-detectors, not mechanical
    measurements. Their records stay visible in the payload for
    inspection, but M, the measured/incomplete lists and K count only
    mechanical detectors. An ordinary complete measured zero still
    counts as measured coverage.
    """
    potentials = {
        "python": {
            "smells": _record(24),
            "dupes": _record(0),
            "logs": _record(10, complete=False),
            "review": _record(100),
            "stale_wontfix": _record(0),
            "concerns": _record(5),
            "subjective_review": _record(7),
        }
    }
    declared = {"python": ["smells", "dupes", "logs", "review"]}
    evidence = build_score_evidence(potentials, declared)
    assert evidence["measured_checks"] == 24
    assert evidence["measured_detectors"] == ["dupes", "smells"]
    assert evidence["incomplete_detectors"] == ["logs"]
    assert evidence["coverage"] == 2 / 3
    by_lang = evidence["by_language"]["python"]
    assert by_lang["measured_checks"] == 24
    assert by_lang["declared_detectors"] == ["dupes", "logs", "smells"]
    # Underlying records are untouched and still inspectable.
    assert by_lang["records"]["review"]["value"] == 100
    assert by_lang["records"]["review"]["complete"] is True
    assert complete_detector_ids(potentials) == {"dupes", "smells"}


def test_attribution_denominator_movements_skip_excluded_pseudo_detectors():
    """Attribution must not name movements the score never had.

    ``_failing_counts`` already excludes scoring-excluded detectors for
    exactly this reason; the denominator side must match, or a ``review``
    constant growing 10→100 reads as score movement it never caused.
    """
    from amussis.engine._scoring.attribution import compute_score_attribution

    result = compute_score_attribution(
        {},
        {},
        {"python": {"review": 10, "stale_wontfix": 0}},
        {"python": {"review": 100, "stale_wontfix": 5, "smells": 24}},
    )
    assert set(result.denominator_movement) == {"smells"}
    assert result.denominator_movement["smells"].after == 24


def test_score_evidence_without_declared_set_claims_no_coverage():
    evidence = build_score_evidence({"python": {"unused": _record(10)}})
    assert evidence["measured_checks"] == 10
    assert evidence["coverage"] is None
    assert evidence["by_language"]["python"]["coverage"] is None


# --- merge record writes (golden partial/unconfirmed) ------------------


def _smells_issue(idx: int) -> dict:
    return {
        "id": f"out-{idx}",
        "file": f"src/out{idx}.py",
        "detector": "smells",
        "status": "open",
        "confidence": "high",
        "tier": 3,
        "summary": "x",
        "zone": "production",
    }


def _merged_state(extra_options: dict | None = None) -> dict:
    state = empty_state()
    findings = [_smells_issue(i) for i in range(20)]
    merge_scan(
        state,
        findings,
        MergeScanOptions(lang="python", scan_path=".", potentials={"smells": 24}),
    )
    assert state["strict_score"] == 16.7
    if extra_options is not None:
        merge_scan(state, [], MergeScanOptions(lang="python", **extra_options))
    return state


def test_full_then_partial_keeps_headline_and_records_scoped():
    state = _merged_state({"scan_path": "src/sub", "potentials": {"smells": 4}})
    record = state["potentials"]["python"]["smells"]
    assert record["value"] == 24
    assert record["complete"] is True
    assert record["scoped"]["value"] == 4
    assert state["strict_score"] == 16.7


def test_full_then_unconfirmed_keeps_headline_and_records_scoped():
    state = _merged_state(
        {
            "scan_path": ".",
            "potentials": {"smells": 10},
            "unconfirmed_detectors": frozenset({"smells"}),
        }
    )
    record = state["potentials"]["python"]["smells"]
    assert record["value"] == 24
    assert record["complete"] is True
    assert record["scoped"]["value"] == 10


def test_partial_only_has_no_complete_headline():
    state = empty_state()
    merge_scan(
        state,
        [_smells_issue(0)],
        MergeScanOptions(lang="python", scan_path="src/sub", potentials={"smells": 4}),
    )
    record = state["potentials"]["python"]["smells"]
    assert record["complete"] is False
    assert record["scoped"]["value"] == 4
    assert state["scoring_integrity"]["degraded"] is True


def test_unconfirmed_only_has_no_complete_coverage():
    state = empty_state()
    merge_scan(
        state,
        [_smells_issue(0)],
        MergeScanOptions(
            lang="python",
            scan_path=".",
            potentials={"smells": 10},
            unconfirmed_detectors=frozenset({"smells"}),
        ),
    )
    evidence = build_score_evidence(state["potentials"], {"python": ["smells"]})
    assert evidence["measured_checks"] == 0
    assert evidence["by_language"]["python"]["coverage"] == 0.0


# --- synthesis eligibility ----------------------------------------------


def test_only_complete_headlines_prevent_synthesis_marking():
    issues = _issues(_check_issue(0, "unused"), _check_issue(1, "unused"))
    merged, synthesized = _synthesize_denominators(
        {"unused": 10}, issues, eligible_detectors=frozenset()
    )
    # Incomplete value stays in the payload for sample computations...
    assert merged == {"unused": 10}
    # ...but cannot prevent the degraded/synthesized marking.
    assert synthesized == {"unused": 10}

    merged, synthesized = _synthesize_denominators(
        {"unused": 10}, issues, eligible_detectors=frozenset({"unused"})
    )
    assert merged == {"unused": 10}
    assert synthesized == {}


def test_incomplete_record_state_is_degraded_complete_is_not():
    def scored(potential_entry: object) -> dict:
        state = empty_state()
        state["potentials"] = {"python": {"unused": potential_entry}}
        state["work_items"] = _issues(_check_issue(0, "unused"))
        recompute_stats(state)
        return state

    incomplete = scored(_record(10, complete=False))
    assert incomplete["scoring_integrity"]["degraded"] is True
    assert incomplete["score_evidence"]["measured_checks"] == 0

    complete = scored(_record(10))
    assert complete["scoring_integrity"]["degraded"] is False
    assert complete["score_evidence"]["measured_checks"] == 10


# --- incomplete headlines never certify a clean headline -------------------


def test_first_narrowed_clean_scan_abstains_from_the_headline():
    """A clean subtree measured first is not a project-wide 100.

    Regression: the first-ever scan narrowed to ``src/cleanzone`` recorded
    only incomplete headlines, yet every score surface read an unqualified
    100/100 with 100.0% dimension rows, because clean incomplete potentials
    voted a perfect pass rate at full weight.
    """
    from amussis.state_score_snapshot import (
        incomplete_scope_qualification,
        measured_score_snapshot,
    )

    state = empty_state()
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            scan_path="src/cleanzone",
            potentials={"unused": 10, "naming": 8, "logs": 8},
        ),
    )

    record = state["potentials"]["python"]["unused"]
    assert record["complete"] is False
    assert record["scope"] == "src/cleanzone"
    assert not state.get("dimension_scores")
    # The stored placeholder is never the manufactured perfect score.
    assert state["strict_score"] != 100.0
    assert state["overall_score"] != 100.0
    # Every display-grade reader abstains instead of certifying 100.
    assert measured_score_snapshot(state) == (None, None, None, None)
    evidence = state["score_evidence"]
    assert evidence["measured_checks"] == 0
    assert evidence["incomplete_detectors"] == ["logs", "naming", "unused"]
    qualification = incomplete_scope_qualification(state)
    assert qualification is not None
    assert "src/cleanzone" in qualification


def test_first_narrowed_dirty_scan_charges_findings_as_partial_scope():
    """Counted findings against a scoped denominator still charge — marked.

    The scoped potential stays the denominator (the partial measurement is
    preserved), synthesis marks the basis degraded, and the dimension
    payload, the health breakdown, the scorecard projection and the
    terminal dimension entry all state the partial scope.
    """
    from amussis.app.output.dimensions import (
        _scorecard_entry_suffix,
        scorecard_dimension_entries,
    )
    from amussis.engine.scorecard.projection import scorecard_dimensions_payload

    state = empty_state()
    issue = _check_issue(0, "unused")
    issue["file"] = "src/cleanzone/a.py"
    merge_scan(
        state,
        [issue],
        MergeScanOptions(
            lang="python", scan_path="src/cleanzone", potentials={"unused": 10}
        ),
    )

    assert state["strict_score"] == 90.0
    assert state["strict_score"] < 100.0
    assert state["scoring_integrity"]["degraded"] is True

    code_quality = state["dimension_scores"]["Code quality"]
    assert code_quality["score"] == 90.0
    assert code_quality["partial_scope"] is True
    assert code_quality["partial_detectors"] == ["unused"]
    assert code_quality["partial_scopes"] == ["src/cleanzone"]

    entry = next(
        e
        for e in compute_health_breakdown(state["dimension_scores"])["entries"]
        if e["name"] == "Code quality"
    )
    assert entry["partial_scope"] is True
    assert entry["status"] == "partial_scope"

    rows = {
        row["name"]: row
        for row in scorecard_dimensions_payload(
            state, dim_scores=state["dimension_scores"]
        )
    }
    assert rows["Code quality"]["partial_scope"] is True
    assert rows["Code quality"]["partial_detectors"] == ["unused"]
    assert rows["Code quality"]["partial_scopes"] == ["src/cleanzone"]

    entries = {
        e["name"]: e
        for e in scorecard_dimension_entries(
            state, dim_scores=state["dimension_scores"]
        )
    }
    assert entries["Code quality"]["partial_scope"] is True
    assert "partial scope: src/cleanzone" in _scorecard_entry_suffix(
        entries["Code quality"]
    )


def test_status_dimension_table_tags_a_partial_scope_row(capsys):
    from amussis.app.commands.status.render_dimensions import (
        render_objective_dimensions,
    )

    state = empty_state()
    issue = _check_issue(0, "unused")
    issue["file"] = "src/cleanzone/a.py"
    merge_scan(
        state,
        [issue],
        MergeScanOptions(
            lang="python", scan_path="src/cleanzone", potentials={"unused": 10}
        ),
    )

    render_objective_dimensions(state["dimension_scores"], lowest_name=None, bar_len=15, state=state)
    out = capsys.readouterr().out
    assert "Code quality" in out
    assert "[partial scope: src/cleanzone]" in out


def test_dirty_partial_headline_is_flagged_on_plan_and_by_language_surfaces():
    """A dirty narrowed-first headline abstains as a project measurement.

    The stored state keeps strict 90.0 and its dimension drill-down, but
    every readable potential is incomplete, so the measured headline is
    ``None``: the plan header and dimension rows say partial, the
    by-language row and aggregate carry ``None`` scores with the scope
    qualification, and no plan baseline or target is seeded from the
    scoped number.
    """
    from amussis.app.commands.helpers.by_language import (
        language_score_row,
        whole_document_aggregate,
    )
    from amussis.app.commands.scan.plan_reconcile_scores import (
        _seed_plan_start_scores,
    )
    from amussis.engine.planning.render import _plan_dimension_table, _plan_header

    state = empty_state()
    issue = _check_issue(0, "unused")
    issue["file"] = "src/cleanzone/a.py"
    merge_scan(
        state,
        [issue],
        MergeScanOptions(
            lang="python", scan_path="src/cleanzone", potentials={"unused": 10}
        ),
    )
    assert state["strict_score"] == 90.0

    header = "\n".join(_plan_header(state, state.get("stats", {})))
    assert "Partial scope" in header
    assert "src/cleanzone" in header

    table = "\n".join(_plan_dimension_table(state))
    assert "(partial scope)" in table

    row = language_score_row("python", state)
    assert row["partial_scope"] is True
    assert "src/cleanzone" in str(row["scope_qualification"])

    aggregate = whole_document_aggregate(state, [row])
    assert aggregate is not None
    assert aggregate["strict_score"] is None
    assert aggregate["overall_score"] is None
    assert aggregate["partial_scope"] is True
    assert "src/cleanzone" in str(aggregate["scope_qualification"])

    plan: dict[str, object] = {}
    assert _seed_plan_start_scores(plan, state) is False
    assert "plan_start_scores" not in plan
    # The partial number itself survives in stored state and drill-down.
    assert state["strict_score"] == 90.0
    assert state["dimension_scores"]["Code quality"]["score"] == 90.0


def test_resolve_query_payload_abstains_on_incomplete_only_state(monkeypatch):
    """Resolve does not re-measure; its query payload must not assert stored.

    Regression: ``_write_resolve_query_entry`` read the raw stored tuple, so
    resolving on a narrowed-first state re-published the seeded score into
    query.json after scan/status had abstained. Prev fields stay raw.
    """
    from amussis.app.commands.resolve.apply import _write_resolve_query_entry
    from amussis.app.commands.resolve.selection import ResolveQueryContext

    captured: dict[str, object] = {}

    def _capture(payload, *, context):
        captured.update(payload)

    monkeypatch.setattr(
        "amussis.app.commands.resolve.apply._write_query_best_effort", _capture
    )

    merge_scan(
        state := empty_state(),
        [],
        MergeScanOptions(
            lang="python", scan_path="src/cleanzone", potentials={"unused": 10}
        ),
    )
    context = ResolveQueryContext(
        patterns=["x"],
        status="fixed",
        resolved=[],
        next_command="amussis next",
        prev_overall=80.0,
        prev_objective=79.0,
        prev_strict=78.0,
        prev_verified=77.0,
        attestation="t",
        narrative={},
        state=state,
    )
    _write_resolve_query_entry(context)

    assert captured["overall_score"] is None
    assert captured["strict_score"] is None
    assert captured["verified_strict_score"] is None
    assert captured["prev_overall_score"] == 80.0
    assert captured["prev_strict_score"] == 78.0


def test_partial_frozen_baseline_is_qualified_after_current_goes_full(capsys):
    """A partial baseline keeps its caveat once the current score is complete.

    The baseline number and delta arithmetic are unchanged (90.0 → 100),
    but the human frozen-delta displays must still say the start was scoped;
    the qualification also survives serialization of the seeded dict.
    """
    import json
    from types import SimpleNamespace

    from amussis.app.commands.helpers.queue_progress import (
        plan_start_qualification,
        print_objective_drained_banner,
    )
    from amussis.app.commands.helpers.queue_progress_render import format_queue_block
    from amussis.app.commands.scan.plan_reconcile_scores import (
        _seed_plan_start_scores,
    )
    from amussis.app.commands.scan.reporting.summary import _show_score_reveal
    from amussis.state_score_snapshot import ScoreSnapshot

    # Production door only: a complete dirty ``unused`` scan (strict 90)
    # beside a clean narrowed ``dupes`` scan. The mixed measurement
    # publishes, so seeding stamps the baseline; the fully-abstained
    # Duplication dimension is what qualifies it. (An incomplete-only
    # state like a narrowed-first scan never reaches this door -- the
    # measured snapshot abstains and seeding refuses.)
    state = empty_state()
    issue = _check_issue(0, "unused")
    merge_scan(
        state,
        [issue],
        MergeScanOptions(lang="python", scan_path=".", potentials={"unused": 10}),
    )
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python", scan_path="src/sub", potentials={"dupes": 10}
        ),
    )
    plan: dict[str, object] = {}
    assert _seed_plan_start_scores(plan, state) is True
    assert plan["plan_start_scores"]["strict"] == 90.0  # type: ignore[index]
    assert plan["plan_start_scores"]["partial_scope"] is True  # type: ignore[index]
    assert "Duplication" in str(plan["plan_start_scores"]["scope_qualification"])  # type: ignore[index]

    # Serialised qualification survives a JSON round-trip of the plan dict.
    round_tripped = json.loads(json.dumps(plan))
    qualification = plan_start_qualification(round_tripped)
    assert qualification is not None
    assert "Duplication" in qualification

    # Score-reveal (queue cycle complete) against a now-complete current.
    reveal_state = dict(state)
    reveal_state["_plan_start_scores_for_reveal"] = dict(
        round_tripped["plan_start_scores"]  # type: ignore[arg-type]
    )
    _show_score_reveal(reveal_state, ScoreSnapshot(100.0, 100.0, 100.0, 100.0))  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "Plan-start baseline partial scope" in out
    assert "Duplication" in out
    assert "(+10.0)" in out  # arithmetic unchanged: 90.0 -> 100

    breakdown = SimpleNamespace(
        focus_cluster=None,
        display_total=3,
        display_plan_ordered=0,
        workflow=0,
        subjective=1,
        skipped=0,
        plan_ordered=0,
    )
    block = format_queue_block(
        breakdown,
        frozen_score=90.0,
        live_score=100.0,
        frozen_qualification=qualification,
    )
    assert any("Plan-start baseline partial scope" in text for text, _ in block)

    print_objective_drained_banner(
        90.0, 1, breakdown, frozen_qualification=qualification
    )
    out = capsys.readouterr().out
    assert "partial-scope baseline" in out
    assert "Duplication" in out

    # The next-command frozen nudge path carries the same qualification.
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown
    from amussis.app.commands.next.render_nudges import _render_frozen_queue_status

    rendered = _render_frozen_queue_status(
        strict_score=100.0,
        plan_start_strict=90.0,
        breakdown=QueueBreakdown(queue_total=3, subjective=1),
        plan_start_qualification=qualification,
    )
    assert rendered is True
    out = capsys.readouterr().out
    assert "Plan-start baseline partial scope" in out
    assert "Duplication" in out


def test_complete_clean_scan_stays_perfect_and_unmarked():
    from amussis.state_score_snapshot import (
        incomplete_scope_qualification,
        measured_score_snapshot,
    )

    state = empty_state()
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python", scan_path=".", potentials={"unused": 10, "naming": 8}
        ),
    )

    assert state["strict_score"] == 100.0
    assert measured_score_snapshot(state).strict == 100.0
    code_quality = state["dimension_scores"]["Code quality"]
    assert code_quality["score"] == 100.0
    assert "partial_scope" not in code_quality
    assert incomplete_scope_qualification(state) is None


def test_incomplete_sibling_entry_cannot_hide_behind_a_complete_language():
    """Eligibility is per entry, not per bare detector name.

    A complete python headline must not bless the incomplete rust entry of
    the same detector: dirty, the pair charges degraded and partial; clean,
    the incomplete entry abstains and only the complete value counts.
    """
    def scored(issues: dict) -> dict:
        state = empty_state()
        state["potentials"] = {
            "python": {"unused": _record(10)},
            "rust": {
                "unused": {**_record(100, complete=False), "scope": "src/rs"}
            },
        }
        state["work_items"] = issues
        state["last_scan"] = "2026-01-01T00:00:00+00:00"
        state["scan_metadata"] = {"source": "scan"}
        recompute_stats(state)
        return state

    dirty_issue = _check_issue(0, "unused")
    dirty_issue["file"] = "src/rs/a.rs"
    dirty = scored({dirty_issue["id"]: dirty_issue})
    code_quality = dirty["dimension_scores"]["Code quality"]
    # Both entries feed while the detector carries a counted finding...
    assert code_quality["checks"] == 110
    # ...but the incomplete share is disclosed, not blessed complete.
    assert dirty["scoring_integrity"]["degraded"] is True
    assert code_quality["partial_scope"] is True
    assert code_quality["partial_scopes"] == ["src/rs"]
    reason = dirty["scoring_integrity"]["reason"]
    assert "complete headline" in reason
    assert "incomplete scoped sibling" in reason
    assert "only an incomplete scoped denominator" not in reason

    clean = scored({})
    clean_quality = clean["dimension_scores"]["Code quality"]
    assert clean_quality["checks"] == 10
    # The clean incomplete entry abstained, but its dimension is still
    # disclosed as partial: a clean read over a partial basis is partial.
    assert clean_quality["partial_scope"] is True
    assert clean_quality["partial_detectors"] == ["unused"]
    assert clean_quality["partial_scopes"] == ["src/rs"]


def test_zero_incomplete_headline_reason_is_fresh_synthesis() -> None:
    state = empty_state()
    state["potentials"] = {
        "python": {
            "unused": {**_record(0, complete=False), "scope": "src/rs"}
        }
    }
    issue = _check_issue(0, "unused")
    issue["file"] = "src/rs/a.py"
    state["work_items"] = _issues(issue)
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    recompute_stats(state)

    integrity = state["scoring_integrity"]
    assert integrity["degraded"] is True
    assert integrity["unscored_detectors"] == {"unused": 1}
    reason = integrity["reason"]
    assert "without a scan denominator" in reason
    assert "incomplete scoped denominator" not in reason


def test_migrated_v5_potential_reason_names_migrated_provenance() -> None:
    """A migrated legacy denominator is not "no scan denominator".

    A v5 integer potential wraps as ``{complete: false, scope: "unknown"}``
    with no scan stamp: the detector *has* a denominator, only its
    provenance is unknown history. The integrity reason must say that,
    never claim the scan reported findings without a denominator.
    """
    from amussis.engine._state.potential_migration import migrate_v5_to_v6

    state = empty_state()
    state["potentials"] = {"python": {"unused": 10}}
    migrate_v5_to_v6(state)
    record = state["potentials"]["python"]["unused"]
    assert record["complete"] is False
    assert record["scope"] == "unknown"
    assert record["scan"] is None
    state["work_items"] = _issues(_check_issue(0, "unused"))
    recompute_stats(state)

    integrity = state["scoring_integrity"]
    assert integrity["degraded"] is True
    assert integrity["unscored_detectors"] == {"unused": 10}
    reason = integrity["reason"]
    assert reason != "detector reported findings without a scan denominator"
    assert "migrated" in reason
    assert "no scan provenance" in reason


def test_mixed_state_marks_dimension_of_clean_abstained_detector() -> None:
    """A clean incomplete detector abstains; its dimension still reads partial.

    In a mixed state the complete headlines publish a measured headline,
    while the clean incomplete entry contributes no vote. The dimension
    that detector participates in must be marked partial, a fully
    complete dimension beside it stays unmarked, and the abstainer stays
    visible in ``score_evidence``.
    """
    from amussis.state_score_snapshot import measured_score_snapshot

    state = empty_state()
    state["potentials"] = {
        "python": {
            "unused": _record(10),
            "naming": {**_record(10, complete=False), "scope": "src/sub"},
            "dupes": _record(10),
        }
    }
    state["work_items"] = _issues(_check_issue(0, "unused"))
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    recompute_stats(state)

    code_quality = state["dimension_scores"]["Code quality"]
    assert code_quality["partial_scope"] is True
    assert code_quality["partial_detectors"] == ["naming"]
    assert code_quality["partial_scopes"] == ["src/sub"]
    assert "partial_scope" not in state["dimension_scores"]["Duplication"]
    assert state["score_evidence"]["incomplete_detectors"] == ["naming"]
    # Mixed measurement still publishes its headline.
    assert measured_score_snapshot(state).strict is not None


# --- strict-first integer leading display --------------------------------


def test_status_lead_line_is_strict_first_integer():
    from amussis.app.commands.status.summary import score_summary_lines

    lines = score_summary_lines(
        overall_score=99.9,
        objective_score=98.4,
        strict_score=99.9,
        verified_strict_score=99.9,
    )
    assert lines[0][0].startswith("\n  Scores: strict 99/100")
    assert "99.9" not in lines[0][0]

    exact = score_summary_lines(
        overall_score=100.0,
        objective_score=100.0,
        strict_score=100.0,
        verified_strict_score=100.0,
    )
    assert "strict 100/100" in exact[0][0]


def test_next_north_star_shows_integer_strict(capsys):
    import amussis.app.commands.next.render_nudges as nudges

    nudges._render_north_star(strict_score=99.9, target_strict_score=100.0)
    out = capsys.readouterr().out
    assert "strict 99/100" in out
    assert "99.9" not in out
    # The gap itself stays on the one-decimal display value: 99.9 is
    # truthfully 0.1 below a 100 target even though the lead reads 99.
    assert "+0.1 needed" in out


def test_next_north_star_warns_about_blockers_when_target_is_met(capsys):
    import amussis.app.commands.next.render_nudges as nudges

    nudges._render_north_star(
        strict_score=100.0, target_strict_score=100.0, blocking_open=2
    )
    out = capsys.readouterr().out
    assert "meets target" in out
    assert "2 open blockers remain" in out


def test_next_north_star_stays_green_without_blockers(capsys):
    import amussis.app.commands.next.render_nudges as nudges

    nudges._render_north_star(
        strict_score=100.0, target_strict_score=100.0, blocking_open=0
    )
    out = capsys.readouterr().out
    assert "meets target" in out
    assert "blocker" not in out


def test_scorecard_channels_are_strict_first_integer():
    image_mod = pytest.importorskip("PIL.Image")
    image_draw_mod = pytest.importorskip("PIL.ImageDraw")

    from amussis.app.output.scorecard_parts import draw as draw_mod
    from amussis.state_score_snapshot import ScoreSnapshot

    assert draw_mod._CHANNEL_SPECS[0][0] == "Strict"
    image = image_mod.new("RGB", (8, 8))
    measure = image_draw_mod.Draw(image)
    scores = ScoreSnapshot(overall=88.8, objective=80.0, strict=99.9, verified=77.7)
    channels, _geometry = draw_mod._layout_summary(
        measure, draw_mod._fonts(), scores, top=0
    )
    assert [channel["label"] for channel in channels] == [
        "Strict",
        "Overall",
        "Verified strict",
    ]
    assert channels[0]["value"] == 99.9
    assert channels[0]["text"] == "99%"
    assert channels[1]["text"] == "88%"
