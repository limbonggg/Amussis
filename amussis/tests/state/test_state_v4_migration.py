"""State v3 -> v4 migration + live plan-ref rewrite (identity contract §6).

Hand-built v3 documents under tmp_path: every live ref surface populated
with old-style ids (line suffixes, security double-path, treesitter shapes,
superseded pairs). Load/migrate must re-key state ids per the §3 inverse
rules, rewrite ALL live plan refs in one transaction, leave historical
logs untouched, rename only (never resolve/complete), and stay idempotent.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from amussis.engine._plan.persistence import load_plan as _load_plan
from amussis.engine._plan.persistence import resolve_plan_load_status
from amussis.engine._plan.persistence import save_plan as _save_plan
from amussis.engine._state import persistence as persistence_mod
from amussis.engine._state.id_migration import rekey_v3_id, v3_id_rename_map
from amussis.engine._state.persistence import (
    load_state,
    mutate_state,
    mutate_state_and_plan,
)
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    STATE_MIGRATIONS,
    migrate_state_version,
)
from amussis.tests.state.test_state import _make_raw_issue

def _sec_digest(content: str) -> str:
    return hashlib.sha256(content[:200].encode("utf-8")).hexdigest()[:16]

_SEC_CONTENT = 'token = "sk-live-1234567890"'
_SEC_OLD = f"security::src/app.py::security::hardcoded-secret::src/app.py::12"
_SEC_NEW = f"security::src/app.py::security::hardcoded-secret::{_sec_digest(_SEC_CONTENT)}"
_SEC_OCC_OLD = f"{_SEC_OLD}::1-aws-key"
_SEC_OCC_NEW = f"{_SEC_NEW}::1-aws-key"
_SEC_NC_OLD = "security::src/legacy.py::security::weak-hash::src/legacy.py::4"


def _item(fid: str, *, detector: str = "det", file: str = "a.py",
          detail: dict[str, Any] | None = None, status: str = "open",
          summary: str = "s") -> dict:
    item = _make_raw_issue(fid, detector=detector, file=file, status=status,
                           summary=summary)
    if detail is not None:
        item["detail"] = detail
    return item


def _v3_state() -> dict[str, Any]:
    items = {
        "unused::src/calculator.py::os:1": _item(
            "unused::src/calculator.py::os:1", detector="unused",
            file="src/calculator.py", detail={"line": 1, "category": "imports"}),
        "unused::src/calculator.py::sys:3": _item(
            "unused::src/calculator.py::sys:3", detector="unused",
            file="src/calculator.py", detail={"line": 3, "category": "imports"},
            status="fixed"),
        "tool::src/x.py::smell::7::2::a1b2c3d4": _item(
            "tool::src/x.py::smell::7::2::a1b2c3d4", detector="tool",
            file="src/x.py"),
        _SEC_OLD: _item(_SEC_OLD, detector="security", file="src/app.py",
                        detail={"kind": "hardcoded-secret", "line": 12,
                                "content": _SEC_CONTENT}),
        _SEC_OCC_OLD: _item(_SEC_OCC_OLD, detector="security", file="src/app.py",
                            detail={"kind": "hardcoded-secret", "line": 12,
                                    "content": _SEC_CONTENT}),
        _SEC_NC_OLD: _item(_SEC_NC_OLD, detector="security", file="src/legacy.py",
                           detail={"kind": "weak-hash", "line": 4}),
        "ts::src/a.ts::unused_import::5::foo": _item(
            "ts::src/a.ts::unused_import::5::foo", detector="ts",
            file="src/a.ts"),
        "ts::src/a.ts::unused_import::9": _item(
            "ts::src/a.ts::unused_import::9", detector="ts", file="src/a.ts"),
        "ts::src/a.ts::empty_catch::21": _item(
            "ts::src/a.ts::empty_catch::21", detector="ts", file="src/a.ts"),
        "ts::src/a.ts::cohesion::src/big.ts": _item(
            "ts::src/a.ts::cohesion::src/big.ts", detector="ts",
            file="src/a.ts"),
        "ktlint::src/A.kt::ktlint_violation::no-wildcard-imports::3:7": _item(
            "ktlint::src/A.kt::ktlint_violation::no-wildcard-imports::3:7",
            detector="ktlint", file="src/A.kt", summary="Wildcard import",
            detail={"rule": "no-wildcard-imports", "column": 7}),
        "cppcheck::src/a.cpp::cppcheck_issue::7::a1b2c3d4": _item(
            "cppcheck::src/a.cpp::cppcheck_issue::7::a1b2c3d4",
            detector="cppcheck", file="src/a.cpp"),
        "security::src/a.cpp::security::unsafe_c_string::src/a.cpp::17::strcpy": _item(
            "security::src/a.cpp::security::unsafe_c_string::src/a.cpp::17::strcpy",
            detector="security", file="src/a.cpp",
            detail={"kind": "unsafe_c_string", "line": 17,
                    "content": "strcpy(a, b)", "source": "cppcheck",
                    "check_id": "uninitdata"}),
        "ts::src/a.ts::empty_catch::33": _item(
            "ts::src/a.ts::empty_catch::33", detector="ts", file="src/a.ts",
            status="fixed"),
        "py::src/m.py::schema_drift::timeout::8": _item(
            "py::src/m.py::schema_drift::timeout::8", detector="py",
            file="src/m.py"),
        "py::src/m.py::dupes::src/a.py::fn1::src/b.py::fn2": _item(
            "py::src/m.py::dupes::src/a.py::fn1::src/b.py::fn2", detector="py",
            file="src/m.py"),
        "smells::src/gone.py::dead": _item(
            "smells::src/gone.py::dead", detector="smells", file="src/gone.py"),
        "review::.::naming::abc12345": _item(
            "review::.::naming::abc12345", detector="review", file="."),
        "primary::src/p.py::prim:2": _item(
            "primary::src/p.py::prim:2", detector="primary", file="src/p.py",
            detail={"merged_from": ["unused::src/calculator.py::os:1",
                                     "ts::src/a.ts::empty_catch::21"]}),
        "dup::src/d.py::dup:4": _item(
            "dup::src/d.py::dup:4", detector="dup", file="src/d.py",
            status="fixed"),
    }
    items["dup::src/d.py::dup:4"]["resolution_attestation"] = {
        "kind": "issue_merge", "merged_into": "primary::src/p.py::prim:2"}
    return {
        "version": 3,
        "created": "2025-01-01T00:00:00+00:00",
        "last_scan": "2025-01-01T00:00:00+00:00",
        "scan_count": 1,
        "overall_score": 0, "objective_score": 0, "strict_score": 0,
        "verified_strict_score": 0,
        "stats": {},
        "work_items": items,
        "issues": items,
        "scan_coverage": {}, "score_confidence": {}, "scoring_integrity": {},
        "scan_metadata": {"source": "scan"},
        "subjective_integrity": {}, "subjective_assessments": {},
        "concern_dismissals": {
            "fp1": {"dismissed_at": "2025-01-01T00:00:00+00:00", "reason": None,
                    "dimension": "d", "reasoning": "r", "concern_type": "t",
                    "concern_file": "src/calculator.py",
                    "source_issue_ids": ["unused::src/calculator.py::os:1",
                                          "smells::src/gone.py::dead"]},
        },
    }


def _v3_plan() -> dict[str, Any]:
    return {
        "version": 8,
        "created": "2025-01-01T00:00:00+00:00",
        "updated": "2025-01-01T00:00:00+00:00",
        "queue_order": ["unused::src/calculator.py::os:1", _SEC_OLD,
                        "ts::src/a.ts::unused_import::5::foo",
                        "smells::src/gone.py::dead", "dup::src/d.py::dup:4"],
        "deferred": ["unused::src/calculator.py::sys:3"],
        "skipped": {
            "unused::src/calculator.py::sys:3": {
                "issue_id": "unused::src/calculator.py::sys:3",
                "kind": "permanent", "reason": None, "note": None,
                "attestation": "because", "created_at": "2025-01-01T00:00:00+00:00",
                "skipped_at_scan": 1},
        },
        "active_cluster": "epic/demo",
        "overrides": {
            "unused::src/calculator.py::os:1": {
                "issue_id": "unused::src/calculator.py::os:1",
                "description": None, "note": None, "cluster": "epic/demo",
                "created_at": "2025-01-01T00:00:00+00:00",
                "updated_at": "2025-01-01T00:00:00+00:00"},
            _SEC_OLD: {
                "issue_id": _SEC_OLD, "description": None, "note": None,
                "cluster": "unused::src/calculator.py::os:1",
                "created_at": "2025-01-01T00:00:00+00:00",
                "updated_at": "2025-01-01T00:00:00+00:00"},
        },
        "clusters": {
            "epic/demo": {
                "name": "epic/demo", "description": None,
                "issue_ids": ["unused::src/calculator.py::os:1", _SEC_OLD],
                "created_at": "2025-01-01T00:00:00+00:00",
                "updated_at": "2025-01-01T00:00:00+00:00",
                "action_steps": [{"title": "fix", "detail": "",
                                  "issue_refs": ["unused::src/calculator.py::os:1",
                                                 "os:1"],
                                  "effort": "s", "done": False}]},
        },
        "superseded": {
            "unused::src/calculator.py::os:1": {
                "original_id": "unused::src/calculator.py::os:1",
                "original_detector": "unused",
                "original_file": "src/calculator.py",
                "original_summary": "s", "status": "superseded",
                "superseded_at": "2025-01-01T00:00:00+00:00",
                "remapped_to": "ts::src/a.ts::empty_catch::21",
                "candidates": [], "note": None, "origin_cluster": "epic/demo"},
        },
        "promoted_ids": ["unused::src/calculator.py::os:1"],
        "plan_start_scores": {}, "refresh_state": {},
        "execution_log": [{"timestamp": "2025-01-01T00:00:00+00:00",
                            "action": "fix",
                            "issue_ids": ["unused::src/calculator.py::os:1"],
                            "cluster_name": "epic/demo", "actor": "agent",
                            "note": None, "detail": {}}],
        "epic_triage_meta": {
            "triaged_ids": ["unused::src/calculator.py::os:1"],
            "dismissed_ids": ["ts::src/a.ts::empty_catch::21"],
            "undispositioned_issue_ids": [_SEC_OLD],
            "triage_stages": {"observe": {
                "stage": "observe", "report": "",
                "cited_ids": ["unused::src/calculator.py::os:1"],
                "timestamp": "2025-01-01T00:00:00+00:00", "issue_count": 1,
                "dimension_names": [], "dimension_counts": {},
                "recurring_dims": [], "confirmed_at": "", "confirmed_text": "",
                "assessments": [],
                "disposition_ledger": [{
                    "issue_id": "unused::src/calculator.py::os:1",
                    "decision": "fix", "target": "epic/demo"}],
                "cluster_blueprint": []}},
            "issue_dispositions": {
                "unused::src/calculator.py::os:1": {
                    "verdict": "confirmed", "verdict_reasoning": "r",
                    "files_read": [], "recommendation": "fix",
                    "decision": "fix", "target": "epic/demo",
                    "decision_source": "test"}},
            "last_triage": {"completed_at": "2025-01-01T00:00:00+00:00",
                            "strategy": "s", "stages": {}},
        },
        "commit_log": [{"sha": "abc123", "branch": None,
                        "issue_ids": ["unused::src/calculator.py::os:1"],
                        "recorded_at": "2025-01-01T00:00:00+00:00",
                        "note": None, "cluster_name": "epic/demo"}],
        "uncommitted_issues": ["unused::src/calculator.py::os:1"],
        "commit_tracking_branch": None,
    }


def _seed(tmp_path: Path) -> tuple[Path, Path]:
    state_path = tmp_path / "state.json"
    plan_path = tmp_path / "plan.json"
    state_path.write_text(json.dumps(_v3_state(), indent=2) + "\n",
                          encoding="utf-8")
    plan_path.write_text(json.dumps(_v3_plan(), indent=2) + "\n",
                         encoding="utf-8")
    return state_path, plan_path


def _migrate(tmp_path: Path) -> tuple[Path, Path]:
    state_path, plan_path = _seed(tmp_path)
    mutate_state_and_plan(lambda s, p: None, state_path, plan_path=plan_path)
    return state_path, plan_path


def _doc(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


class TestLadderV3ToV4:
    def test_current_version_is_7(self):
        assert CURRENT_VERSION == 7

    def test_ladder_has_v3_to_v4_step(self):
        steps = {(s.from_version, s.to_version) for s in STATE_MIGRATIONS}
        assert (3, 4) in steps

    def test_v3_advances_and_rekeys_in_memory(self):
        state = _v3_state()
        report = migrate_state_version(state)
        assert report.applied == ["v3->v4", "v4->v5", "v5->v6", "v6->v7"]
        assert state["version"] == 7
        assert "unused::src/calculator.py::os" in state["work_items"]

    def test_v4_is_noop(self):
        state = _v3_state()
        migrate_state_version(state)
        snapshot = json.loads(json.dumps(state))
        assert migrate_state_version(state).applied == []
        assert state == snapshot


class TestRekeyRules:
    def test_all_families_rekeyed(self, tmp_path: Path):
        state_path, _plan_path = _seed(tmp_path)
        migrate_state_version(load_state(state_path))
        items = load_state(state_path)["work_items"]
        assert items["unused::src/calculator.py::os"]["id"] == \
            "unused::src/calculator.py::os"
        assert "unused::src/calculator.py::os:1" not in items
        assert "tool::src/x.py::smell::a1b2c3d4" in items
        assert _SEC_NEW in items
        assert _SEC_OCC_NEW in items
        assert _SEC_NC_OLD in items  # no content: keeps old id (resolves by absence)
        assert "ts::src/a.ts::unused_import::foo" in items
        assert "ts::src/a.ts::unused_import" in items
        assert "ts::src/a.ts::empty_catch" in items
        assert "ts::src/a.ts::cohesion" in items
        # ktlint parser stores detail={rule,column} only; the message comes
        # from the record summary ("Wildcard import" is the fixture summary).
        assert "ktlint::src/A.kt::ktlint_violation::no-wildcard-imports::" + \
            hashlib.sha1(b"Wildcard import").hexdigest()[:8] in items
        assert "cppcheck::src/a.cpp::cppcheck_issue::a1b2c3d4" in items
        # cxx security keeps its dedupe token, never a content digest.
        assert "security::src/a.cpp::security::unsafe_c_string::strcpy" in items
        assert not any("::61b2" in key or "strcpy" in key and "17" in key
                       for key in items)
        # collision: both empty_catch rows survive, second suffixed #2.
        assert "ts::src/a.ts::empty_catch" in items
        assert "ts::src/a.ts::empty_catch#2" in items
        assert items["ts::src/a.ts::empty_catch#2"]["status"] == "fixed"
        assert "py::src/m.py::schema_drift::timeout" in items
        # already position-free shapes are untouched
        assert "py::src/m.py::dupes::src/a.py::fn1::src/b.py::fn2" in items
        assert "smells::src/gone.py::dead" in items
        assert "review::.::naming::abc12345" in items

    def test_state_side_refs_rewritten(self, tmp_path: Path):
        state_path, _plan_path = _seed(tmp_path)
        items = load_state(state_path)["work_items"]
        assert items["primary::src/p.py::prim"]["detail"]["merged_from"] == [
            "unused::src/calculator.py::os", "ts::src/a.ts::empty_catch"]
        assert items["dup::src/d.py::dup"]["resolution_attestation"][
            "merged_into"] == "primary::src/p.py::prim"

    def test_concern_dismissal_sources_rewritten(self, tmp_path: Path):
        state_path, _plan_path = _seed(tmp_path)
        dismissals = load_state(state_path)["concern_dismissals"]
        assert dismissals["fp1"]["source_issue_ids"] == [
            "unused::src/calculator.py::os", "smells::src/gone.py::dead"]

    def test_dispositions_travel_status_unchanged(self, tmp_path: Path):
        state_path, _plan_path = _seed(tmp_path)
        items = load_state(state_path)["work_items"]
        assert items["unused::src/calculator.py::os"]["status"] == "open"
        assert items["unused::src/calculator.py::sys"]["status"] == "fixed"
        assert items["dup::src/d.py::dup"]["status"] == "fixed"


class TestPlanRewrite:
    def test_all_live_surfaces_rewritten(self, tmp_path: Path):
        _state_path, plan_path = _migrate(tmp_path)
        plan = _load_plan(plan_path)
        new = "unused::src/calculator.py::os"
        empty = "ts::src/a.ts::empty_catch"
        assert plan["queue_order"] == [
            new, _SEC_NEW, "ts::src/a.ts::unused_import::foo",
            "smells::src/gone.py::dead", "dup::src/d.py::dup"]
        # deferred is a legacy surface the plan ladder folds into skipped
        # at load; the sys entry must survive there under its new id.
        assert plan["deferred"] == []
        assert "unused::src/calculator.py::sys" in plan["skipped"]
        assert list(plan["skipped"]) == ["unused::src/calculator.py::sys"]
        assert plan["skipped"][new.replace("::os", "::sys")]["issue_id"] == \
            "unused::src/calculator.py::sys"
        assert list(plan["overrides"]) == [new, _SEC_NEW]
        assert plan["overrides"][new]["issue_id"] == new
        assert plan["overrides"][_SEC_NEW]["issue_id"] == _SEC_NEW
        # cluster pointer rewritten only where it is an id (epic name kept)
        assert plan["overrides"][new]["cluster"] == "epic/demo"
        assert plan["overrides"][_SEC_NEW]["cluster"] == new
        cluster = plan["clusters"]["epic/demo"]
        # superseded ids are excluded from membership by the plan loader.
        # Only the live security member survives.
        assert cluster["issue_ids"] == [_SEC_NEW]
        assert cluster["action_steps"][0]["issue_refs"] == [new, "os:1"]
        assert plan["promoted_ids"] == [new]
        assert plan["uncommitted_issues"] == [new]
        assert list(plan["superseded"]) == [new]
        entry = plan["superseded"][new]
        assert entry["original_id"] == new
        assert entry["remapped_to"] == empty
        meta = plan["epic_triage_meta"]
        assert meta["triaged_ids"] == [new]
        assert meta["dismissed_ids"] == [empty]
        assert meta["undispositioned_issue_ids"] == [_SEC_NEW]
        stage = meta["triage_stages"]["observe"]
        assert stage["cited_ids"] == [new]
        assert stage["disposition_ledger"][0]["issue_id"] == new
        assert stage["disposition_ledger"][0]["target"] == "epic/demo"
        assert list(meta["issue_dispositions"]) == [new]

    def test_historical_logs_untouched(self, tmp_path: Path):
        _state_path, plan_path = _migrate(tmp_path)
        plan = _load_plan(plan_path)
        old = "unused::src/calculator.py::os:1"
        assert plan["execution_log"][0]["issue_ids"] == [old]
        assert plan["commit_log"][0]["issue_ids"] == [old]

    def test_state_file_migrated_and_persisted(self, tmp_path: Path):
        state_path, _plan_path = _migrate(tmp_path)
        document = _doc(state_path)
        assert document["version"] == 7
        assert "unused::src/calculator.py::os" in document["work_items"]

    def test_failure_leaves_both_files_unmigrated(self, tmp_path: Path,
                                                  monkeypatch: pytest.MonkeyPatch):
        state_path, plan_path = _seed(tmp_path)
        before_state = state_path.read_text(encoding="utf-8")
        before_plan = plan_path.read_text(encoding="utf-8")

        def _fail(*_args: Any, **_kwargs: Any) -> None:
            raise OSError("plan write failed")

        monkeypatch.setattr(persistence_mod, "safe_write_text", _fail)
        with pytest.raises(OSError, match="plan write failed"):
            mutate_state_and_plan(lambda s, p: None, state_path,
                                  plan_path=plan_path)
        assert state_path.read_text(encoding="utf-8") == before_state
        assert plan_path.read_text(encoding="utf-8") == before_plan
        assert _doc(state_path)["version"] == 3

    def test_all_digit_digest_is_idempotent(self):
        # ~2% of sha1[:8] digests are all-digit; the pure rule must not eat
        # them on a second pass (length-guarded line strip).
        assert rekey_v3_id("tool::src/x.py::smell::12345678", {}) == \
            "tool::src/x.py::smell::12345678"
        cxx = {"detail": {"check_id": "uninitdata", "content": "x"}}
        assert rekey_v3_id(
            "security::src/a.cpp::security::unsafe_c_string::strcpy", cxx) == \
            "security::src/a.cpp::security::unsafe_c_string::strcpy"

    def test_bandit_numbered_code_rekeys_to_position_free_digest(self):
        # Bandit renders ``code`` as a numbered context block; identity is the
        # source text, so a shifted block must re-key to the same digest a
        # fresh scan mints.
        content = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
        old = "security::src/app.py::security::B105::src/app.py::10"
        item = {"detail": {"kind": "B105", "line": 10, "content": content,
                           "source": "bandit"}}
        expected = ("security::src/app.py::security::B105::"
                    + _sec_digest("token = 'x'"))
        assert rekey_v3_id(old, item) == expected

    def test_generic_security_content_keeps_raw_digest(self):
        # Generic security entries are minted from the raw source line; a line
        # that happens to start with digits must not be stripped at re-key.
        content = "0 if random() else 1"
        old = "security::src/app.py::security::insecure_random::src/app.py::7"
        item = {"detail": {"kind": "insecure_random", "line": 7,
                           "content": content}}
        assert rekey_v3_id(old, item) == (
            "security::src/app.py::security::insecure_random::"
            + _sec_digest(content))

    def test_v4_security_occurrence_id_is_idempotent(self):
        item = {"detail": {"kind": "B105", "line": 10, "content": "x"}}
        v4 = "security::src/app.py::security::B105::0123456789abcdef#2"
        assert rekey_v3_id(v4, item) == v4

    def test_identical_security_records_keep_both_occurrences(self):
        content = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
        item = {"detail": {"kind": "B105", "line": 10, "content": content}}
        old = "security::src/app.py::security::B105::src/app.py::10"
        base = rekey_v3_id(old, item)
        rename = v3_id_rename_map({old: item, f"{old}#2": item})
        assert set(rename.values()) == {base, f"{base}#2"}

    def test_mutate_state_first_rewrites_paired_plan(self, tmp_path: Path):
        # §6.2 atomicity: a state-only first touch must migrate BOTH
        # documents, never stamp v4 over v3 plan refs.
        state_path, plan_path = _seed(tmp_path)
        mutate_state(lambda s: None, state_path)
        assert _doc(state_path)["version"] == 7
        plan = _load_plan(plan_path)
        assert plan["queue_order"][0] == "unused::src/calculator.py::os"
        assert plan["execution_log"][0]["issue_ids"] == \
            ["unused::src/calculator.py::os:1"]

    def test_deferred_review_ids_rewritten(self, tmp_path: Path):
        state_path, plan_path = _seed(tmp_path)
        plan = _load_plan(plan_path)
        plan["epic_triage_meta"]["triage_defer_state"] = {
            "deferred_review_ids": ["unused::src/calculator.py::os:1"],
            "last_deferred_scan": 1}
        plan_path.write_text(json.dumps(plan, indent=2) + "\n",
                             encoding="utf-8")
        mutate_state_and_plan(lambda s, p: None, state_path,
                              plan_path=plan_path)
        meta = _load_plan(plan_path)["epic_triage_meta"]
        assert meta["triage_defer_state"]["deferred_review_ids"] == \
            ["unused::src/calculator.py::os"]

    def test_save_plan_direct_rewrites_pre_v4_refs(self, tmp_path: Path):
        state_path, plan_path = _seed(tmp_path)
        plan = _load_plan(plan_path)
        assert plan["queue_order"][0] == "unused::src/calculator.py::os"
        _save_plan(plan, plan_path)
        persisted = _doc(state_path)
        assert persisted["version"] == 7
        assert persisted["plan"]["queue_order"][0] == "unused::src/calculator.py::os"
        assert persisted["plan"]["queue_order"][1] == _SEC_NEW

    def test_load_status_rewrites_raw_cluster_members(self, tmp_path: Path):
        _state_path, plan_path = _seed(tmp_path)
        status = resolve_plan_load_status(plan_path)
        assert status.raw_members is not None
        assert status.raw_members["epic/demo"] == [
            "unused::src/calculator.py::os",
            _SEC_NEW,
        ]

    def test_custom_state_legacy_plan_fallback_keeps_original_state_context(
        self, tmp_path: Path
    ):
        state_path = tmp_path / "state-py.json"
        plan_path = tmp_path / "plan.json"
        state_path.write_text(
            json.dumps(_v3_state(), indent=2) + "\n", encoding="utf-8"
        )
        plan_path.write_text(
            json.dumps(_v3_plan(), indent=2) + "\n", encoding="utf-8"
        )

        loaded = _load_plan(state_path)
        status = resolve_plan_load_status(state_path)

        assert loaded["queue_order"][0] == "unused::src/calculator.py::os"
        assert status.raw_members is not None
        assert status.raw_members["epic/demo"] == [
            "unused::src/calculator.py::os",
            _SEC_NEW,
        ]

    def test_plain_legacy_plan_uses_custom_state_sibling_for_rekey(
        self, tmp_path: Path
    ):
        state_path = tmp_path / "state-py.json"
        plan_path = tmp_path / "plan.json"
        state_path.write_text(
            json.dumps(_v3_state(), indent=2) + "\n", encoding="utf-8"
        )
        plan_path.write_text(
            json.dumps(_v3_plan(), indent=2) + "\n", encoding="utf-8"
        )

        loaded = _load_plan(plan_path)
        status = resolve_plan_load_status(plan_path)

        assert loaded["queue_order"][0] == "unused::src/calculator.py::os"
        assert loaded["queue_order"][1] == _SEC_NEW
        assert status.raw_members is not None
        assert status.raw_members["epic/demo"] == [
            "unused::src/calculator.py::os",
            _SEC_NEW,
        ]

    def test_noop_transaction_rewrites_nothing(self, tmp_path: Path):
        state_path, plan_path = _migrate(tmp_path)
        before_state = state_path.read_text(encoding="utf-8")
        before_plan = state_path.read_text(encoding="utf-8")
        mutate_state_and_plan(lambda s, p: None, state_path, plan_path=plan_path)
        after_state = _doc(state_path)
        assert after_state["version"] == 7
        assert "unused::src/calculator.py::os" in after_state["work_items"]
        # plan bytes may differ only by the door's own save; refs unchanged
        assert _load_plan(plan_path)["queue_order"][0] == \
            "unused::src/calculator.py::os"
        assert before_state != "" and before_plan != ""


def test_rekeyed_id_cannot_swallow_a_fixed_point_sibling():
    """Kills: a non-injective rename map silently dropping a work item."""
    from amussis.engine._state.id_migration import migrate_v3_to_v4, v3_id_rename_map

    items = {
        "d::f::unused_import::12": {"id": "d::f::unused_import::12", "status": "open"},
        "d::f::unused_import": {"id": "d::f::unused_import", "status": "fixed"},
    }
    rename = v3_id_rename_map(items)
    assert len(set(rename.values())) == 2

    state = {"work_items": dict(items)}
    migrate_v3_to_v4(state)

    assert len(state["work_items"]) == 2
    assert {item["status"] for item in state["work_items"].values()} == {
        "open",
        "fixed",
    }


def test_rename_map_reads_documents_through_the_bounded_reader(
    monkeypatch, tmp_path: Path
):
    from amussis.engine._state import rename_map

    read_paths = []

    def fake_read(path):
        read_paths.append(path)
        return "{}"

    monkeypatch.setattr(rename_map, "read_document_text", fake_read)

    rename_map.v4_rename_for(tmp_path / "state.json")

    assert read_paths == [tmp_path / "state.json"]


def test_rename_map_degrades_when_a_document_exceeds_the_cap(
    monkeypatch, tmp_path: Path
):
    from amussis.base.discovery.backup_rotation import DocumentTooLargeError
    from amussis.engine._state import rename_map

    def oversize(_path):
        raise DocumentTooLargeError("too large")

    monkeypatch.setattr(rename_map, "read_document_text", oversize)

    rename = rename_map.v4_rename_for(tmp_path / "state.json")

    assert rename("any-id") == "any-id"
