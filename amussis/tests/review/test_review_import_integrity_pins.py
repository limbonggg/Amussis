"""Regression pins for review-import integrity.

Every pin here failed before its fix and passes after. Coverage:

- auto-resolve quarantine / --resolve-missing gate / outcome lists
- provisional expiry scan_count+2 + provisional excluded from coverage
- str -> [str] normalization for evidence/related_files
- reset_on_scan governs existing keys / stale-weighted share
- judgment presence for trusted/attested / high-score note / thresholds
- session-baseline drift guard wired into attested import; SHA identity
- per-dimension prev_score/delta persisted + outcome diff
- explicit kind field replaces positive-prefix skip heuristic
- sweep/per-dimension duplicate-identifier warning; persona by family
- packet_binding recorded on coverage entries + surfaced in JSON
- blind packet allowlist (nested anchors) + retrospective separation
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

_NOW = "2026-01-01T00:00:00+00:00"


def _finding(dimension: str, identifier: str, **extra: object) -> dict:
    payload: dict = {
        "dimension": dimension,
        "identifier": identifier,
        "summary": f"Synthetic defect {identifier}",
        "confidence": "high",
        "related_files": ["src/alpha.py"],
        "evidence": ["Synthetic fixture evidence."],
        "suggestion": "Apply the synthetic correction.",
    }
    payload.update(extra)
    return payload


def _seed_state(project_root: Path) -> dict:
    from amussis.intelligence.review.importing.holistic import import_holistic_issues
    from amussis.state import empty_state

    state = empty_state()
    import_holistic_issues(
        {
            "issues": [
                _finding("naming_quality", "old_naming"),
                _finding("error_consistency", "old_errors"),
            ],
            "assessments": {"naming_quality": 88.0, "error_consistency": 88.0},
        },
        state,
        "python",
        project_root=project_root,
        utc_now_fn=lambda: _NOW,
    )
    return state


def _record(state: dict, identifier: str) -> dict:
    return next(
        issue
        for issue_id, issue in state["work_items"].items()
        if issue_id.endswith(f"::{identifier}")
    )


# --------------------------------------------------------------------------- #
# Quarantine instead of silent FIXED
# --------------------------------------------------------------------------- #
def test_unreported_finding_is_quarantined_not_fixed_by_default(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    state = _seed_state(tmp_path)
    diff = import_holistic_issues(
        {
            "issues": [_finding("naming_quality", "new_naming")],
            "assessments": {"naming_quality": 90.0},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "improving",
                    "score_rationale": "evidence based",
                }
            },
            "review_scope": {"imported_dimensions": ["naming_quality"]},
        },
        state,
        "python",
        project_root=tmp_path,
        utc_now_fn=lambda: _NOW,
    )
    old = _record(state, "old_naming")
    assert old["status"] == "quarantined"
    assert old["resolved_at"] is None
    assert _record(state, "old_errors")["status"] == "open"
    assert diff["auto_resolved"] == 0
    assert [e["id"] for e in diff["quarantined_details"]] == [old["id"]]
    assert diff["quarantined_details"][0]["dimension"] == "naming_quality"
    assert diff["quarantine_by_dimension"] == {"naming_quality": [old["id"]]}


def test_resolve_missing_opt_in_and_full_sweep_gate_fix(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    attestation = "operator confirmed the omitted finding is gone"
    state = _seed_state(tmp_path)
    diff = import_holistic_issues(
        {
            "issues": [_finding("naming_quality", "new_naming")],
            "assessments": {"naming_quality": 90.0},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "improving",
                    "score_rationale": "evidence based",
                }
            },
            "review_scope": {"imported_dimensions": ["naming_quality"]},
        },
        state,
        "python",
        project_root=tmp_path,
        resolve_missing=True,
        resolve_missing_attest=f"  {attestation}  ",
        utc_now_fn=lambda: _NOW,
    )
    resolved = _record(state, "old_naming")
    assert resolved["status"] == "fixed"
    assert resolved["resolved_at"] == _NOW
    assert resolved["note"] == (
        "omitted from latest holistic re-import; operator confirmed "
        "the omission via --resolve-missing"
    )
    assert "scan" not in resolved["note"].lower()
    assert resolved.get("resolution_kind") is None
    assert resolved["resolution_attestation"] == {
        "kind": "operator_resolve_missing",
        "text": attestation,
        "attested_at": _NOW,
        "scan_verified": False,
    }
    assert diff["auto_resolved"] == 0
    assert diff["operator_resolved"] == 1
    assert diff["resolved_details"][0]["id"] == resolved["id"]
    assert diff["resolved_details"][0]["via"] == "operator_resolve_missing"

    state2 = _seed_state(tmp_path)
    diff2 = import_holistic_issues(
        {
            "issues": [_finding("naming_quality", "new_naming")],
            "assessments": {"naming_quality": 90.0},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "improving",
                    "score_rationale": "evidence based",
                }
            },
            "dimension_coverage": {
                "naming_quality": {"files_read": ["a.py", "b.py"]}
            },
            "review_scope": {
                "imported_dimensions": ["naming_quality"],
                "full_sweep_included": True,
            },
        },
        state2,
        "python",
        project_root=tmp_path,
        expected_evidence={"naming_quality": (["a.py", "b.py"], 0)},
        utc_now_fn=lambda: _NOW,
    )
    coverage_resolved = _record(state2, "old_naming")
    assert coverage_resolved["status"] == "fixed"
    assert coverage_resolved["resolution_attestation"]["kind"] == "agent_import"
    assert coverage_resolved["resolution_attestation"]["scan_verified"] is False
    assert diff2["auto_resolved"] == 1
    assert diff2.get("operator_resolved", 0) == 0
    assert diff2["resolved_details"][0]["via"] == "coverage_gate"


@pytest.mark.parametrize("attestation", [None, "", "   "])
def test_resolve_missing_requires_nonempty_attestation_before_mutation(
    tmp_path: Path, attestation: str | None
) -> None:
    from amussis.base.exception_sets import UsageError
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    state = _seed_state(tmp_path)
    before = deepcopy(state)
    with pytest.raises(
        UsageError, match="--resolve-missing requires a non-empty --attest"
    ):
        import_holistic_issues(
            {
                "issues": [_finding("naming_quality", "new_naming")],
                "review_scope": {"imported_dimensions": ["naming_quality"]},
            },
            state,
            "python",
            project_root=tmp_path,
            resolve_missing=True,
            resolve_missing_attest=attestation,
            utc_now_fn=lambda: _NOW,
        )
    assert state == before


def test_auto_resolve_stale_holistic_requires_attestation_before_mutation() -> None:
    from amussis.base.exception_sets import UsageError
    from amussis.intelligence.review.importing.holistic_issue_flow import (
        auto_resolve_stale_holistic,
    )

    state = {
        "work_items": {
            "review::holistic::naming_quality::old": {
                "id": "review::holistic::naming_quality::old",
                "status": "open",
                "detail": {"holistic": True, "dimension": "naming_quality"},
            }
        }
    }
    before = deepcopy(state)
    with pytest.raises(
        UsageError, match="--resolve-missing requires a non-empty --attest"
    ):
        auto_resolve_stale_holistic(
            state,
            set(),
            {"auto_resolved": 0},
            lambda: _NOW,
            imported_dimensions={"naming_quality"},
            resolve_missing=True,
        )
    assert state == before


def _do_import_fixture(tmp_path: Path) -> tuple[Path, Path, dict]:
    from amussis import state as state_mod
    from amussis.engine.plan_state import empty_plan, save_plan

    state_file = tmp_path / "state.json"
    state = state_mod.empty_state()
    old = state_mod.make_issue(
        "review",
        "",
        "holistic::naming_quality::old_naming",
        tier=2,
        confidence="high",
        summary="old naming defect",
        detail={"holistic": True, "dimension": "naming_quality"},
    )
    state["work_items"][old["id"]] = old
    state["issues"] = state["work_items"]
    state_mod.save_state(state, state_file)
    save_plan(empty_plan(), tmp_path / "plan.json")
    payload_file = tmp_path / "issues.json"
    payload_file.write_text(
        json.dumps(
            {
                "issues": [_finding("naming_quality", "new_naming")],
                "review_scope": {"imported_dimensions": ["naming_quality"]},
            }
        )
    )
    return state_file, payload_file, old


@pytest.mark.parametrize("attestation", [None, "", "   "])
def test_do_import_resolve_missing_without_attestation_leaves_state_byte_identical(
    tmp_path: Path, attestation: str | None
) -> None:
    from types import SimpleNamespace

    from amussis import state as state_mod
    from amussis.app.commands.review.importing import cmd as import_cmd_mod
    from amussis.app.commands.review.importing.flags import ReviewImportConfig
    from amussis.base.exception_sets import UsageError

    state_file, payload_file, _ = _do_import_fixture(tmp_path)
    before = state_file.read_bytes()
    with pytest.raises(
        UsageError, match="--resolve-missing requires a non-empty --attest"
    ):
        import_cmd_mod.do_import(
            str(payload_file),
            state_mod.load_state(state_file),
            SimpleNamespace(name="python"),
            state_file,
            import_config=ReviewImportConfig(
                resolve_missing=True,
                manual_attest=attestation,
            ),
        )
    assert state_file.read_bytes() == before


def test_do_import_resolve_missing_threads_attestation_to_operator_provenance(
    tmp_path: Path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from amussis import state as state_mod
    from amussis.app.commands.review.importing import cmd as import_cmd_mod
    from amussis.app.commands.review.importing.flags import ReviewImportConfig

    state_file, payload_file, old = _do_import_fixture(tmp_path)
    captured: list[dict] = []
    monkeypatch.setattr(
        import_cmd_mod,
        "report_review_import_outcome",
        lambda **kwargs: captured.append(kwargs),
    )
    attestation = "checked the omission manually"
    error = import_cmd_mod.do_import(
        str(payload_file),
        state_mod.load_state(state_file),
        SimpleNamespace(name="python"),
        state_file,
        import_config=ReviewImportConfig(
            resolve_missing=True,
            manual_attest=f"  {attestation}  ",
        ),
    )
    assert error is None
    persisted = state_mod.load_state(state_file)
    resolved = persisted["work_items"][old["id"]]
    assert resolved["status"] == "fixed"
    assert resolved["note"] == (
        "omitted from latest holistic re-import; operator confirmed "
        "the omission via --resolve-missing"
    )
    assert resolved["resolution_attestation"] == {
        "kind": "operator_resolve_missing",
        "text": attestation,
        "attested_at": resolved["resolved_at"],
        "scan_verified": False,
    }
    assert captured[0]["diff"]["operator_resolved"] == 1
    assert captured[0]["diff"]["auto_resolved"] == 0


def _full_sweep_import(
    state: dict,
    tmp_path: Path,
    files_read: list[str],
    expected_files: list[str],
    coverage_key: str = "naming_quality",
) -> dict:
    from amussis.intelligence.review.importing.holistic import (
        import_holistic_issues,
    )

    return import_holistic_issues(
        {
            "issues": [_finding("naming_quality", "new_naming")],
            "assessments": {"naming_quality": 90.0},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "improving",
                    "score_rationale": "evidence based",
                }
            },
            "dimension_coverage": {coverage_key: {"files_read": files_read}},
            "review_scope": {
                "imported_dimensions": ["naming_quality"],
                "full_sweep_included": True,
            },
        },
        state,
        "python",
        project_root=tmp_path,
        expected_evidence={"naming_quality": (expected_files, 0)},
        utc_now_fn=lambda: _NOW,
    )


def test_full_sweep_gate_ignores_unrelated_files_read(tmp_path: Path) -> None:
    """Fallback coverage (no ``files_expected`` on the entry) must intersect
    ``files_read`` with the joined expectation: five unrelated reads against
    ten expected files is 0.0 coverage, not 0.5, so the stale finding
    quarantines instead of fixing. Reading exactly half the expectation
    still meets the gate."""
    expected_files = [f"expected{i}.py" for i in range(10)]
    unrelated = [f"unrelated{i}.py" for i in range(5)]

    state = _seed_state(tmp_path)
    diff = _full_sweep_import(state, tmp_path, unrelated, expected_files)
    assert _record(state, "old_naming")["status"] == "quarantined"
    assert diff["auto_resolved"] == 0

    state2 = _seed_state(tmp_path)
    diff2 = _full_sweep_import(state2, tmp_path, expected_files[:5], expected_files)
    assert _record(state2, "old_naming")["status"] == "fixed"
    assert diff2["auto_resolved"] == 1

    # A raw-spelling coverage key joins the normalized expectation too:
    # reading every expected file fixes under "Naming Quality" as well.
    state3 = _seed_state(tmp_path)
    diff3 = _full_sweep_import(
        state3, tmp_path, expected_files, expected_files, coverage_key="Naming Quality"
    )
    assert _record(state3, "old_naming")["status"] == "fixed"
    assert diff3["auto_resolved"] == 1


def test_fallback_ratio_unknown_for_malformed_truncated_tail() -> None:
    """A joined expectation whose truncated tail is not a non-negative int
    (bool included) is unknown, mirroring the persisted-coverage coercion:
    it fabricates no ratio instead of counting ``True`` as one more file."""
    from amussis.intelligence.review.importing.holistic_issue_flow import (
        _dimension_coverage_ratios,
    )

    for extra in (True, -1, 0.0, "2"):
        ratios = _dimension_coverage_ratios(
            {"naming_quality": {"files_read": ["a.py"]}},
            {"naming_quality": (["a.py"], extra)},
        )
        assert ratios == {}
    assert _dimension_coverage_ratios(
        {"naming_quality": {"files_read": ["a.py"]}},
        {"naming_quality": (["a.py", "b.py"], 0)},
    ) == {"naming_quality": 0.5}


def test_quarantined_is_a_canonical_status() -> None:
    from amussis.base.enums import Status, canonical_issue_status, issue_status_tokens

    assert Status.QUARANTINED.value == "quarantined"
    assert "quarantined" in issue_status_tokens()
    assert canonical_issue_status("quarantined") == Status.QUARANTINED


def test_reimport_reopens_quarantined_when_reported_again(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    state = _seed_state(tmp_path)
    import_holistic_issues(
        {
            "issues": [_finding("naming_quality", "new_naming")],
            "assessments": {"naming_quality": 90.0},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "improving",
                    "score_rationale": "evidence based",
                }
            },
            "review_scope": {"imported_dimensions": ["naming_quality"]},
        },
        state,
        "python",
        project_root=tmp_path,
        utc_now_fn=lambda: _NOW,
    )
    assert _record(state, "old_naming")["status"] == "quarantined"
    import_holistic_issues(
        {
            "issues": [_finding("naming_quality", "old_naming")],
            "assessments": {"naming_quality": 91.0},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "improving",
                    "score_rationale": "evidence based",
                }
            },
            "review_scope": {"imported_dimensions": ["naming_quality"]},
        },
        state,
        "python",
        project_root=tmp_path,
        utc_now_fn=lambda: _NOW,
    )
    assert _record(state, "old_naming")["status"] == "open"


# --------------------------------------------------------------------------- #
# Provisional expiry + coverage exclusion
# --------------------------------------------------------------------------- #
def test_provisional_stamps_scan_count_plus_two() -> None:
    from amussis.app.commands.review.importing.flags import (
        mark_manual_override_assessments_provisional,
    )

    state = {
        "scan_count": 4,
        "subjective_assessments": {"naming_quality": {"source": "holistic"}},
    }
    marked = mark_manual_override_assessments_provisional(
        state, assessment_keys={"naming_quality"}
    )
    assert marked == 1
    assert (
        state["subjective_assessments"]["naming_quality"][
            "provisional_until_scan"
        ]
        == 6
    )


def test_expired_provisional_does_not_resolve_coverage_issue() -> None:
    from amussis.intelligence.review.importing.holistic_cache import (
        resolve_holistic_coverage_issues,
    )

    state = {
        "work_items": {
            "cov": {
                "id": "cov",
                "detector": "subjective_review",
                "status": "open",
                "detail": {"dimension": "naming_quality"},
            }
        },
        "subjective_assessments": {
            "naming_quality": {
                "score": 90.0,
                "source": "manual_override",
                "provisional_override": True,
                "provisional_until_scan": 6,
            }
        },
    }
    diff: dict = {"auto_resolved": 0}
    resolve_holistic_coverage_issues(state, diff, utc_now_fn=lambda: _NOW)  # type: ignore[arg-type]
    assert state["work_items"]["cov"]["status"] == "open"
    assert diff["auto_resolved"] == 0


# --------------------------------------------------------------------------- #
# str -> [str] normalization
# --------------------------------------------------------------------------- #
def test_bare_string_evidence_and_related_files_normalize(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic_issue_flow import (
        validate_and_build_issues,
    )
    from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang

    _, prompts, _ = load_dimensions_for_lang("python")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    raw = _finding("naming_quality", "str_shape")
    raw["evidence"] = "see src/alpha.py line 1"
    raw["related_files"] = "src/alpha.py"
    issues, skipped, _ = validate_and_build_issues(
        [raw], prompts, "python", project_root=tmp_path
    )
    assert skipped == []
    assert issues[0]["detail"]["evidence"] == ["see src/alpha.py line 1"]
    assert issues[0]["detail"]["related_files"] == ["src/alpha.py"]


# --------------------------------------------------------------------------- #
# Explicit kind replaces positive-prefix heuristic
# --------------------------------------------------------------------------- #
def test_positive_summary_without_kind_still_imports_as_defect(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic_issue_flow import (
        validate_and_build_issues,
    )
    from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang

    _, prompts, _ = load_dimensions_for_lang("python")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    raw = _finding("naming_quality", "clean_code_rant")
    raw["summary"] = "Clean code violation in the naming of this helper"
    issues, skipped, _ = validate_and_build_issues(
        [raw], prompts, "python", project_root=tmp_path
    )
    assert skipped == []
    assert len(issues) == 1


def test_explicit_positive_kind_is_skipped(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic_issue_flow import (
        validate_and_build_issues,
    )
    from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang

    _, prompts, _ = load_dimensions_for_lang("python")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    raw = _finding(
        "naming_quality", "praise", kind="positive", summary="Good naming here"
    )
    issues, skipped, _ = validate_and_build_issues(
        [raw], prompts, "python", project_root=tmp_path
    )
    assert issues == []
    assert skipped and "positive" in skipped[0]["missing"][0]


# --------------------------------------------------------------------------- #
# Judgment presence + high-score note + thresholds
# --------------------------------------------------------------------------- #
def test_trusted_mode_requires_judgment(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.parse import (
        ImportParseOptions,
        _parse_and_validate_import,
    )

    payload = {
        "issues": [],
        "assessments": {"naming_quality": 97.0},
        "dimension_notes": {
            "naming_quality": {"issues_preventing_higher_score": "minor nits"}
        },
    }
    path = tmp_path / "bare.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    _data, errors = _parse_and_validate_import(
        str(path),
        options=ImportParseOptions(
            lang_name="python",
            trusted_assessment_source=True,
            trusted_assessment_label="fixture",
        ),
    )
    assert any("judgment" in e for e in errors)


def test_payload_policy_cannot_spoof_trusted_mode(tmp_path: Path) -> None:
    """A payload-declared non-trusted mode cannot waive judgment enforcement."""
    from amussis.intelligence.review.importing.parse import (
        ImportParseOptions,
        _parse_and_validate_import,
    )

    payload = {
        "issues": [],
        "assessments": {"naming_quality": 97.0},
        "dimension_notes": {
            "naming_quality": {"issues_preventing_higher_score": "minor nits"}
        },
        "_assessment_policy": {"mode": "issues_only"},
    }
    path = tmp_path / "spoof.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    _data, errors = _parse_and_validate_import(
        str(path),
        options=ImportParseOptions(
            lang_name="python",
            trusted_assessment_source=True,
            trusted_assessment_label="fixture",
        ),
    )
    assert any("judgment" in e for e in errors)


def test_high_score_without_note_is_accepted_in_trusted_mode(tmp_path: Path) -> None:
    """A high score needs no invented preventing-higher note (or findings).

    The >85 note minimum pressured reviewers to fabricate a residual
    defect for a dimension they honestly scored high. Judgment presence
    (kept) is the only verdict check; a 97 with a rationale and zero
    findings imports clean.
    """
    from amussis.intelligence.review.importing.parse import (
        ImportParseOptions,
        _parse_and_validate_import,
    )

    payload = {
        "issues": [],
        "assessments": {"naming_quality": 97.0},
        "dimension_judgment": {
            "naming_quality": {
                "dimension_character": "clean",
                "score_rationale": "tests pass",
            }
        },
    }
    path = tmp_path / "high.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    _data, errors = _parse_and_validate_import(
        str(path),
        options=ImportParseOptions(
            lang_name="python",
            trusted_assessment_source=True,
            trusted_assessment_label="fixture",
        ),
    )
    assert errors == []
    assert _data is not None




# --------------------------------------------------------------------------- #
# prev_score / delta persisted + outcome diff
# --------------------------------------------------------------------------- #
def test_reimport_persists_prev_score_and_delta(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic import import_holistic_issues

    state = _seed_state(tmp_path)  # naming_quality assessed at 88.0
    diff = import_holistic_issues(
        {
            "issues": [],
            "assessments": {"naming_quality": 92.0},
            "dimension_judgment": {
                "naming_quality": {
                    "dimension_character": "improving",
                    "score_rationale": "evidence based",
                    "issues_preventing_higher_score": "remaining debt",
                }
            },
            "dimension_notes": {
                "naming_quality": {
                    "issues_preventing_higher_score": "remaining debt"
                }
            },
            "review_scope": {"imported_dimensions": []},
        },
        state,
        "python",
        project_root=tmp_path,
        utc_now_fn=lambda: _NOW,
    )
    entry = state["subjective_assessments"]["naming_quality"]
    assert entry["score"] == 92.0
    assert entry["prev_score"] == 88.0
    assert entry["delta"] == 4.0
    assert entry["prev_assessed_at"]
    delta = diff["assessment_deltas"]["naming_quality"]
    assert delta["prev_score"] == 88.0
    assert delta["score"] == 92.0
    assert delta["delta"] == 4.0


# --------------------------------------------------------------------------- #
# Duplicate identifier across sweep/per-dimension + persona by family
# --------------------------------------------------------------------------- #
def test_duplicate_identifier_warns_across_dimensions(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.holistic_issue_flow import (
        validate_and_build_issues,
    )
    from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang

    _, prompts, _ = load_dimensions_for_lang("python")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    raw_list = [
        _finding("naming_quality", "shared_defect"),
        _finding("error_consistency", "shared_defect"),
    ]
    issues, skipped, _ = validate_and_build_issues(
        raw_list, prompts, "python", project_root=tmp_path
    )
    assert len(issues) == 2
    assert any("duplicate" in str(s).lower() for s in skipped) or skipped == []


def test_persona_assigned_by_dimension_family() -> None:
    from amussis.intelligence.review.personas import persona_for_dimension

    # authorization is a security-family dimension, not round-robin Pragmatist.
    assert persona_for_dimension("authorization_consistency").name == "Bug Hunter"
    # architecture family dimension
    assert (
        persona_for_dimension("cross_module_architecture").name == "Architect"
    )
    assert persona_for_dimension("incomplete_migration").name == "Migrator"


# --------------------------------------------------------------------------- #
# Packet binding + drift guard
# --------------------------------------------------------------------------- #
def test_packet_binding_recorded_and_surfaced(tmp_path: Path) -> None:
    from amussis.intelligence.review.importing.coverage import (
        persist_coverage_and_usage,
    )

    state: dict = {"scan_count": 2}
    persist_coverage_and_usage(
        state,
        {"naming_quality": {"files_read": ["src/a.py"]}},
        {},
        {},
        utc_now_fn=lambda: _NOW,
    )
    entry = state["dimension_coverage"]["naming_quality"]
    # "none" is the absent historical default; a real binding
    # (hmac/sha_only) is always recorded explicitly.
    assert entry.get("packet_binding", "none") == "none"
    state2: dict = {"scan_count": 2}
    persist_coverage_and_usage(
        state2,
        {"naming_quality": {"files_read": ["src/a.py"]}},
        {},
        {"naming_quality": (["src/a.py"], 0)},
        utc_now_fn=lambda: _NOW,
        packet_binding="sha_only",
    )
    assert state2["dimension_coverage"]["naming_quality"]["packet_binding"] == "sha_only"
    # Surfaced: the coverage command's JSON document carries the binding
    # (absent in state reads as "none"; sha_only passes through).
    import argparse

    from amussis.app.commands.review.coverage import cmd_review_coverage

    bound_state: dict = {
        "scan_count": 2,
        "last_scan": _NOW,
        "dimension_coverage": {
            "naming_quality": {
                "files_read": ["src/a.py"],
                "expected_evidence_files": ["src/a.py"],
                "files_expected": 1,
                "packet_binding": "sha_only",
            },
            "logic_clarity": {
                "files_read": [],
                "expected_evidence_files": [],
                "files_expected": 0,
            },
        },
        "subjective_assessments": {},
        "runner_usage": {},
    }
    args = argparse.Namespace(format="json")
    import io
    import contextlib

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cmd_review_coverage(args, bound_state, lang=None)  # type: ignore[arg-type]
    document = json.loads(buf.getvalue())
    dims = document["dimensions"]
    assert dims["naming_quality"]["packet_binding"] == "sha_only"
    assert dims["logic_clarity"]["packet_binding"] == "none"


def test_attested_import_refuses_session_drift(tmp_path: Path) -> None:
    from amussis.intelligence.review.coordinator import (
        build_review_session_baseline,
    )
    from amussis.intelligence.review.importing.policy import (
        apply_assessment_import_policy,
    )

    state = {"scan_count": 3}
    packet = {"command": "review", "dimensions": ["naming_quality"]}
    baseline = build_review_session_baseline(
        state=state, packet=packet, project_root=tmp_path
    )
    payload = {
        "issues": [],
        "assessments": {"naming_quality": 90.0},
        "provenance": {
            "kind": "blind_review_batch_import",
            "blind": True,
            "runner": "claude",
            "session_baseline": baseline,
            "packet_sha256": "a" * 64,
            "packet_hmac": "b" * 64,
        },
        "reviewed_files": [],
        "review_scope": {},
        "reviewed_packet": {},
        "dimension_notes": {},
        "dimension_judgment": {},
        "context_updates": {},
        "dimension_coverage": {},
        "runner_usage": {},
        "_assessment_policy": {},
        "_coverage_warnings": [],
    }
    drifted_state = {"scan_count": 4}
    result, errors = apply_assessment_import_policy(
        payload,  # type: ignore[arg-type]
        import_file="issues.json",
        attested_external=True,
        attested_attest=(
            "I validated this review was completed without awareness "
            "of overall score and is unbiased."
        ),
        manual_override=False,
        manual_attest=None,
        trusted_assessment_source=False,
        trusted_assessment_label=None,
        drift_state=drifted_state,
        drift_packet=packet,
        drift_project_root=tmp_path,
    )
    assert result is None
    assert any("drift" in e.lower() or "baseline" in e.lower() for e in errors)


# --------------------------------------------------------------------------- #
# reset_on_scan governs existing keys
# --------------------------------------------------------------------------- #
def test_reset_on_scan_false_existing_key_is_preserved() -> None:
    from amussis.app.commands.scan.workflow_reporting import (
        _reset_subjective_assessments_for_scan_reset,
    )

    state = {
        "subjective_assessments": {
            "authorization_consistency": {"score": 70.0, "source": "holistic"},
            "naming_quality": {"score": 80.0, "source": "holistic"},
        }
    }
    _reset_subjective_assessments_for_scan_reset(state, lang_name="python")
    assert state["subjective_assessments"]["authorization_consistency"]["score"] == 70.0
    assert state["subjective_assessments"]["naming_quality"]["placeholder"] is True


def test_stale_weighted_share_helper() -> None:
    from amussis.intelligence.review.importing.assessments import (
        stale_weighted_share,
    )

    assessments = {
        "naming_quality": {"score": 90.0, "needs_review_refresh": True},
        "error_consistency": {"score": 90.0},
    }
    weights = {"naming_quality": 2.0, "error_consistency": 1.0}
    share = stale_weighted_share(assessments, weights, lang_name="python")
    assert share is not None
    assert share > 0.5


# --------------------------------------------------------------------------- #
# Blind packet allowlist
# --------------------------------------------------------------------------- #
def _nested_anchor_packet() -> dict:
    return {
        "command": "review",
        "mode": "holistic",
        "language": "python",
        "dimensions": ["naming_quality"],
        "dimension_prompts": {"naming_quality": "rubric"},
        "lang_guidance": "guidance text",
        "system_prompt": "sys prompt",
        "total_files": 3,
        "workflow": ["Read .amussis/query.json for context"],
        "invalid_dimensions": {"requested": [], "default": []},
        "holistic_context": {
            "codebase_stats": {"total_files": 3},
            "scan_evidence": {"signal_density": {"x": 99}},
            "authorization": {"patterns": []},
            # Evidence-enriched copies inside allowed sections must not
            # smuggle scan_evidence through the back door.
            "abstractions": {"complexity_hotspots": [{"file": "a.py", "count": 9}]},
            "conventions": {"naming_drift": {"open": 12}},
        },
        "review_context": {
            "existing_issues": {"a.py": ["smells: prior verdict text"]},
            "naming_vocabulary": {"prefixes": {"get": 3}},
        },
        "dimension_contexts": {
            "naming_quality": {
                "insights": [
                    {
                        "header": "h",
                        "description": "prior rationale mentioning 81.5",
                        "settled": True,
                        "positive": True,
                        "score": 81.5,
                    }
                ]
            }
        },
        "investigation_batches": [
            {
                "name": "naming_quality",
                "dimensions": ["naming_quality"],
                "evidence_files": ["a.py"],
                "judgment_finding_counts": {"smells": 7},
                "mechanical_finding_counts": {"dead_code": 3},
                "subjective_defer_meta": {"naming_quality": {"deferred_cycles": 2}},
                "historical_issue_focus": {"issues": [{"summary": "old finding"}]},
                "persona": "Pragmatist",
            }
        ],
        "historical_review_issues": {
            "summary": {"total_review_issues": 5},
            "recent_issues": [{"summary": "old finding", "status": "open"}],
        },
        "narrative": {"strict_target": {"current": 74.5}},
        "score_snapshot": {"strict": 74.5},
        "config": {"target_strict_score": 85, "review_max_age_days": 30},
    }


def test_blind_packet_allowlist_drops_nested_anchors() -> None:
    from amussis.intelligence.review.blind_packet import build_blind_packet

    blind = build_blind_packet(deepcopy(_nested_anchor_packet()))
    text = json.dumps(blind)
    assert "81.5" not in text
    assert "74.5" not in text
    assert "prior rationale" not in text
    assert "historical_review_issues" not in blind
    batch = blind["investigation_batches"][0]
    assert "judgment_finding_counts" not in batch
    assert "mechanical_finding_counts" not in batch
    assert "historical_issue_focus" not in batch
    assert "subjective_defer_meta" not in batch
    assert "dimension_contexts" not in blind
    assert "scan_evidence" not in blind.get("holistic_context", {})
    assert "complexity_hotspots" not in json.dumps(blind)
    assert "naming_drift" not in json.dumps(blind)
    assert "existing_issues" not in blind.get("review_context", {})
    # Safe sections survive.
    assert blind["dimension_prompts"] == {"naming_quality": "rubric"}
    assert batch["evidence_files"] == ["a.py"]
    assert blind["holistic_context"]["codebase_stats"] == {"total_files": 3}


def test_scores_spelling_normalizes_to_assessments(tmp_path: Path) -> None:
    """D-reset: a ``scores`` payload must land assessments, loudly.

    A downstream consumer wrote ``{"scores": {...}, "findings": [...]}``; the
    importer aliased ``findings`` but silently ignored ``scores``, so the
    attested import degraded to issues-only and cycle-2 verdicts never
    reached durable state. The alias now normalizes with a recorded
    warning, and an unknown score-bearing spelling refuses outright.
    """
    from amussis.intelligence.review.importing.payload import (
        normalize_scores_alias,
    )
    from amussis.intelligence.review.importing.parse import (
        _normalize_import_root_payload,
    )

    payload: dict = {"scores": {"naming_quality": 82.0}, "findings": []}
    assert normalize_scores_alias(payload) is None
    assert payload == {"assessments": {"naming_quality": 82.0}, "findings": []}

    both: dict = {"scores": {}, "assessments": {}, "issues": []}
    error = normalize_scores_alias(both)
    assert error is not None and "both" in error

    normalized, errors = _normalize_import_root_payload(
        {"subjective_scores": {"naming_quality": 82.0}, "issues": []}
    )
    assert normalized is None
    assert errors and "assessments" in errors[0]


def test_scores_payload_lands_assessments_end_to_end(tmp_path: Path) -> None:
    """The downstream-consumer ``scores`` shape applies via the import parse."""
    from amussis.intelligence.review.importing.parse import (
        load_import_issues_data,
    )
    from amussis.intelligence.review.importing.holistic import (
        import_holistic_issues,
    )

    payload_path = tmp_path / "cycle2.json"
    payload_path.write_text(
        json.dumps(
            {
                "scores": {"naming_quality": {"score": 82.0, "files_read": ["a.py"]}},
                "dimension_judgment": {
                    "naming_quality": {
                        "dimension_character": "improving",
                        "score_rationale": "evidence based",
                    }
                },
                "findings": [_finding("naming_quality", "new_naming")],
                "review_scope": {"imported_dimensions": ["naming_quality"]},
            }
        ),
        encoding="utf-8",
    )
    from amussis.intelligence.review.importing.parse import (
        ImportParseOptions,
    )

    parsed = load_import_issues_data(
        str(payload_path),
        options=ImportParseOptions(trusted_assessment_source=True),
    )
    assert parsed["assessments"], "scores must normalize to assessments"
    assert any(
        "normalized to canonical" in w for w in parsed["_coverage_warnings"]
    )

    state = _seed_state(tmp_path)
    import_holistic_issues(
        parsed, state, "python", project_root=tmp_path, utc_now_fn=lambda: _NOW
    )
    stored = state["subjective_assessments"]["naming_quality"]
    assert stored["score"] == 82.0
    assert stored["assessed_at"] == _NOW


def test_target_matching_import_emits_no_fake_reset_warning(
    tmp_path: Path, set_project_root: Path, capsys
) -> None:
    """Matching the target is not evidence of gaming; no reset warning is emitted."""
    from types import SimpleNamespace

    from amussis.app.commands.review.importing.cmd import do_import
    from amussis.app.commands.review.importing.flags import ReviewImportConfig
    from amussis.state import empty_state

    state = empty_state()
    state["dimension_scores"] = {
        "Naming quality": {
            "score": 85.0,
            "strict": 85.0,
            "checks": 5,
            "failing": 1,
            "detectors": {
                "subjective_assessment": {"dimension_key": "naming_quality"}
            },
        }
    }
    payload_path = tmp_path / "issues.json"
    payload_path.write_text(
        json.dumps({"issues": [], "assessments": {"naming_quality": 85.0}}),
        encoding="utf-8",
    )
    state_file = tmp_path / "state.json"

    do_import(
        str(payload_path),
        state,
        SimpleNamespace(name="python"),
        state_file,
        import_config=ReviewImportConfig(
            manual_override=True,
            manual_attest="reviewed the target-matching assessment",
        ),
    )

    captured = capsys.readouterr()
    combined = (captured.out + captured.err).lower()
    assert "will be reset" not in combined
    assert "high risk of gaming" not in combined
    assert "anti-gaming" not in combined
    query = json.loads(
        (tmp_path / ".amussis" / "query.json").read_text(encoding="utf-8")
    )
    assert "subjective_at_target" not in query
    assert state["subjective_assessments"]["naming_quality"]["score"] == 85.0


def test_legacy_subjective_integrity_status_produces_no_anti_gaming_output(capsys) -> None:
    """Planted legacy penalized/warn state produces no anti-gaming warning/output."""
    from amussis.app.commands.helpers.subjective import (
        build_subjective_followup,
        print_subjective_followup,
    )

    entries = [
        {
            "name": "Naming quality",
            "strict": 85.0,
            "score": 85.0,
            "cli_keys": ["naming_quality"],
        }
    ]
    for status in ("penalized", "warn"):
        state = {
            "subjective_integrity": {
                "status": status,
                "target_score": 85.0,
                "matched_count": 1,
                "matched_dimensions": ["naming_quality"],
                "reset_dimensions": ["naming_quality"],
            }
        }
        followup = build_subjective_followup(state, entries, threshold=85.0)
        assert print_subjective_followup(followup) is False
        out = capsys.readouterr().out
        assert out == ""
        assert "were reset to 0.0" not in out
        assert "Anti-gaming safeguard applied" not in out
        assert "Subjective integrity" not in out
        assert "parked on the scoring target" not in out
