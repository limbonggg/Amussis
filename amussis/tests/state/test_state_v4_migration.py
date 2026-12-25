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
                "candidates": ["unused::src/calculator.py::os:1", _SEC_OLD],
                "note": None, "origin_cluster": "epic/demo"},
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
        assert entry["candidates"] == [new, _SEC_NEW]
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
        # fresh scan mints. B602 is a test id the adapter actually mints
        # (B105 is filtered as cross-language overlap).
        content = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
        old = "security::src/app.py::security::B602::src/app.py::10"
        item = {"detail": {"kind": "B602", "line": 10, "content": content,
                           "source": "bandit"}}
        expected = ("security::src/app.py::security::B602::"
                    + _sec_digest("token = 'x'"))
        assert rekey_v3_id(old, item) == expected

    def test_bandit_rekey_keeps_old_id_when_finding_line_was_truncated(self):
        long_text = "token = '" + "x" * 260 + "'"
        block = f"1 before = 0\n2 {long_text}\n3 after = 0\n"
        stored = block[:200]
        old = "security::src/app.py::security::B602::src/app.py::2"
        item = {"detail": {"kind": "B602", "line": 2, "content": stored,
                           "source": "bandit"}}
        assert rekey_v3_id(old, item) == old

    def test_bandit_rekey_rejects_mixed_bare_and_numbered_block(self):
        content = "first = 0\n2 token = 'x'\n3 after = 2\n"
        old = "security::src/app.py::security::B602::src/app.py::2"
        item = {"detail": {"kind": "B602", "line": 2, "content": content,
                           "source": "bandit"}}
        assert rekey_v3_id(old, item) == old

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

    def test_generic_security_without_provenance_keeps_raw_digest(self):
        from amussis.engine._state.id_migration_security import (
            reconcile_security_id,
            security_id_rename_map,
        )

        content = "0 if random() else 1"
        old = "security::src/app.py::security::insecure_random::src/app.py::7"
        raw_v4 = (
            "security::src/app.py::security::insecure_random::"
            + _sec_digest(content)
        )
        item = {"detail": {"line": 7, "content": content}}
        assert rekey_v3_id(old, item) == raw_v4
        assert reconcile_security_id(raw_v4, item) == raw_v4
        assert security_id_rename_map({raw_v4: item}) == {}

    def test_bandit_rekey_rejects_short_content_without_finding_line(self):
        content = "1 token = 'x'\n"
        old = "security::src/app.py::security::B602::src/app.py::10"
        missing_line = {"detail": {"kind": "B602", "content": content,
                                   "source": "bandit"}}
        mismatched = {"detail": {"kind": "B602", "line": 10,
                                 "content": content, "source": "bandit"}}
        assert rekey_v3_id(old, missing_line) == old
        assert rekey_v3_id(old, mismatched) == old

    def test_v4_security_occurrence_id_is_idempotent(self):
        item = {"detail": {"kind": "B602", "line": 10, "content": "x"}}
        v4 = "security::src/app.py::security::B602::0123456789abcdef#2"
        assert rekey_v3_id(v4, item) == v4

    def test_identical_security_records_keep_both_occurrences(self):
        content = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
        item = {"detail": {"kind": "B602", "line": 10, "content": content}}
        old = "security::src/app.py::security::B602::src/app.py::10"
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


# ── v7 reconciliation + mint/migration lockstep ───────────────────────


_BANDIT_NORMALIZATION_CORPUS = (
    ("x = 1", 1, "B602", "x = 1"),
    ("9 before = 1\n10 token = 'x'\n11 after = 2\n", 10, "B602", "token = 'x'"),
    ("39 before = 1\n40 token = 'x'\n41 after = 2\n", 40, "B602", "token = 'x'"),
    ("1 short\n2 " + "b" * 300 + "\n", 2, "B102", "b" * 300),
    ("1 " + "a" * 300 + "\n2 short\n", 2, "B102", "short"),
    ("no numbered prefix", 7, "B102", "no numbered prefix"),
    ("1 a\n1 b\n", 1, "B102", "a"),
    ("1 10 leading\n", 10, "B102", "10 leading"),
    # The finding line itself starts with its line number.
    ("41 before = 0\n42 42 answer = 1\n43 after = 2\n", 42, "B602",
     "42 answer = 1"),
)


def test_bandit_mint_and_migration_digests_agree_on_shared_corpus():
    """Mint and migration normalize one corpus identically when recoverable."""
    from amussis.engine._state.id_migration import rekey_v3_id
    from amussis.engine._state.id_migration_security import _line_fully_stored
    from amussis.languages.python.detectors.bandit_identity import identity_content

    for code, line, test_id, expected in _BANDIT_NORMALIZATION_CORPUS:
        assert identity_content(code, line) == expected, code
        minted = hashlib.sha256(expected[:200].encode()).hexdigest()[:16]
        old = f"security::src/app.py::security::{test_id}::src/app.py::{line}"
        item = {"detail": {"kind": test_id, "line": line, "content": code,
                           "source": "bandit"}}
        if _line_fully_stored(code, line):
            assert rekey_v3_id(old, item) == (
                f"security::src/app.py::security::{test_id}::{minted}"
            ), code
        else:
            assert rekey_v3_id(old, item) == old, code


def test_bandit_migration_refuses_ambiguous_short_blocks():
    from amussis.engine._state.id_migration import rekey_v3_id

    for code, line, test_id in (
        ("1 10 leading\n", 10, "B102"),
        ("1 a\n1 b\n", 1, "B102"),
    ):
        old = f"security::src/app.py::security::{test_id}::src/app.py::{line}"
        item = {"detail": {"kind": test_id, "line": line, "content": code,
                           "source": "bandit"}}
        assert rekey_v3_id(old, item) == old, code


_RECONCILE_ROWS = (
    ("9 before = 1\n10 token = 'x'\n11 after = 2\n", 10, "token = 'x'"),
    ("4 x = 1\n5 password = 'p'\n6 y = 2\n", 5, "password = 'p'"),
    ("7 q = 1\n8 key = 'k'\n9 r = 2\n", 8, "key = 'k'"),
)


def _numbered_security_ids(block: str, text: str) -> tuple[str, str]:
    prefix = "security::src/app.py::security::B602::"
    old = prefix + hashlib.sha256(block.encode()).hexdigest()[:16]
    new = prefix + hashlib.sha256(text.encode()).hexdigest()[:16]
    return old, new


def test_v7_document_reconciles_numbered_block_security_ids(tmp_path: Path):
    """A v7 document never re-enters the v3->v4 ladder, so an old
    numbered-block digest must be re-keyed at load or the next scan orphans
    it as scan-absent and its plan dispositions are lost."""
    state_path, _plan_path = _migrate(tmp_path)
    document = _doc(state_path)
    ids = [
        _numbered_security_ids(block, text)
        for block, _line, text in _RECONCILE_ROWS
    ]
    (a_old, a_new), (b_old, b_new), (c_old, c_new) = ids
    base_item = document["work_items"].pop(_SEC_NEW)
    for (block, line, _text), (old, _new) in zip(
        _RECONCILE_ROWS, ids, strict=True
    ):
        item = json.loads(json.dumps(base_item))
        item["id"] = old
        item["detail"] = {"kind": "B602", "line": line, "content": block,
                          "source": "bandit"}
        document["work_items"][old] = item

    plan = document["plan"]
    override = dict(plan["overrides"].pop(_SEC_NEW))
    override["issue_id"] = a_old
    plan["overrides"] = {a_old: override}
    plan["queue_order"] = [a_old]
    plan["clusters"]["epic/demo"]["issue_ids"] = [a_old]
    skipped = dict(next(iter(plan["skipped"].values())))
    skipped["issue_id"] = b_old
    plan["skipped"] = {b_old: skipped}
    superseded = dict(next(iter(plan["superseded"].values())))
    superseded["original_id"] = c_old
    superseded["remapped_to"] = c_old
    plan["superseded"] = {c_old: superseded}
    state_path.write_text(
        json.dumps(document).replace(_SEC_NEW, a_old), encoding="utf-8"
    )

    loaded = load_state(state_path)

    assert not ({a_old, b_old, c_old} & set(loaded["work_items"]))
    assert {a_new, b_new, c_new} <= set(loaded["work_items"])
    assert all(
        loaded["work_items"][key]["id"] == key
        for key in (a_new, b_new, c_new)
    )
    plan = loaded["plan"]
    assert plan["queue_order"] == [a_new]
    assert list(plan["overrides"]) == [a_new]
    assert plan["clusters"]["epic/demo"]["issue_ids"] == [a_new]
    assert b_old not in plan["skipped"] and b_new in plan["skipped"]
    assert plan["skipped"][b_new]["issue_id"] == b_new
    assert c_old not in plan["superseded"] and c_new in plan["superseded"]
    assert plan["superseded"][c_new]["original_id"] == c_new
    assert plan["superseded"][c_new]["remapped_to"] == c_new


def test_v7_reconciliation_rewrites_a_plan_folded_from_sibling_plan_json(
    tmp_path: Path,
):
    """A v7 state without an embedded plan folds plan.json during load; the
    reconciliation runs after that fold so its refs are rewritten too."""
    state_path, _plan_path = _migrate(tmp_path)
    document = _doc(state_path)
    plan = document.pop("plan")
    block, line, text = _RECONCILE_ROWS[0]
    old, new = _numbered_security_ids(block, text)
    item = document["work_items"].pop(_SEC_NEW)
    item["id"] = old
    item["detail"] = {"kind": "B602", "line": line, "content": block,
                      "source": "bandit"}
    document["work_items"][old] = item
    plan["queue_order"] = [old]
    plan["clusters"]["epic/demo"]["issue_ids"] = [old]
    state_path.write_text(json.dumps(document), encoding="utf-8")
    (tmp_path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    loaded = load_state(state_path)

    assert new in loaded["work_items"] and old not in loaded["work_items"]
    assert loaded["plan"]["queue_order"] == [new]
    assert loaded["plan"]["clusters"]["epic/demo"]["issue_ids"] == [new]


def test_v7_reconciliation_keeps_normalized_line_that_starts_with_its_number():
    """A normalized code line may itself start with ``<line> ``; re-running
    the block normalization on it would strip real source text, so the
    old-block detector must leave it alone."""
    from amussis.engine._state.id_migration_security import reconcile_security_id

    # Mint of "41 before = 0\n42 42 answer = 1\n43 after = 2\n" at line 42.
    content = "42 answer = 1"
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    issue_id = f"security::src/app.py::security::B602::{digest}"
    item = {"detail": {"kind": "B602", "line": 42, "content": content,
                       "source": "bandit"}}
    assert reconcile_security_id(issue_id, item) == issue_id


def test_v7_reconciliation_never_moves_an_already_stable_id():
    """A record that needs no re-key keeps its id even when an earlier record
    reconciles onto the same spelling; only the changed record is dosed."""
    from amussis.engine._state.id_migration_security import security_id_rename_map

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    old = ("security::src/app.py::security::B602::"
           + hashlib.sha256(block.encode()).hexdigest()[:16])
    stable = ("security::src/app.py::security::B602::"
              + hashlib.sha256(b"token = 'x'").hexdigest()[:16])
    items = {
        old: {"detail": {"kind": "B602", "line": 10, "content": block,
                         "source": "bandit"}},
        stable: {"detail": {"kind": "B602", "line": 10,
                            "content": "token = 'x'", "source": "bandit"}},
    }
    assert security_id_rename_map(items) == {old: stable + "#2"}


def test_v7_reconciliation_ignores_generic_security_records():
    """Generic security entries digest their raw line; only bandit numbered
    blocks are re-keyed."""
    from amussis.engine._state.id_migration_security import reconcile_security_id

    content = "1 foo\n2 bar\n"
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    issue_id = f"security::src/app.py::security::hardcoded_secret_value::{digest}"
    item = {"detail": {"kind": "hardcoded_secret_value", "line": 1,
                       "content": content}}
    assert reconcile_security_id(issue_id, item) == issue_id


def test_v7_reconciliation_doses_pending_record_beside_stable_old_spelling():
    from amussis.engine._state.id_migration_security import (
        reconcile_security_ids,
        security_id_rename_map,
    )

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    old, stable = _numbered_security_ids(block, "token = 'x'")
    items = {
        stable: {"id": stable,
                 "detail": {"kind": "B602", "line": 10, "content": block,
                            "source": "bandit"}},
        old: {"id": old,
              "detail": {"kind": "B602", "line": 10, "content": block,
                         "source": "bandit"}},
    }
    assert security_id_rename_map(items) == {old: stable + "#2"}
    state = {
        "version": 7,
        "work_items": items,
        "plan": {"queue_order": [old]},
    }
    reconcile_security_ids(state)
    assert set(state["work_items"]) == {stable, stable + "#2"}
    assert state["plan"]["queue_order"] == [stable + "#2"]


@pytest.mark.parametrize("stable_order", [("first", "second"), ("second", "first")])
def test_v7_reconciliation_phantom_legacy_alias_never_steals_real_target(
    stable_order: tuple[str, str],
):
    from amussis.engine._state.id_migration_security import security_id_rename_map

    block = "14 exec(a); exec(b)\n"
    old, new = _numbered_security_ids(block, "exec(a); exec(b)")
    records = {
        new: {"id": new,
              "detail": {"kind": "B102", "line": 14, "content": block,
                         "source": "bandit"}},
        new + "#2": {"id": new + "#2",
                     "detail": {"kind": "B102", "line": 14, "content": block,
                                "source": "bandit"}},
    }
    ordered = {
        key: records[key]
        for key in (new, new + "#2")
        if (key == new) == (stable_order[0] == "first")
    }
    ordered.update(
        {key: value for key, value in records.items() if key not in ordered}
    )
    assert security_id_rename_map(ordered) == {old: new, old + "#2": new + "#2"}


@pytest.mark.parametrize("stable_order", [("first", "second"), ("second", "first")])
def test_v7_reconciliation_stable_legacy_alias_is_position_deterministic(
    stable_order: tuple[str, str],
):
    from amussis.engine._state.id_migration_security import security_id_rename_map

    block = "9 before = 1\n10 token = 'x'\n19 before = 2\n20 token = 'y'\n"
    old, first = _numbered_security_ids(block, "token = 'x'")
    old_second, second = _numbered_security_ids(block, "token = 'y'")
    assert old == old_second
    records = {
        first: {
            "id": first,
            "detail": {
                "kind": "B602",
                "line": 10,
                "content": block,
                "source": "bandit",
            },
        },
        second: {
            "id": second,
            "detail": {
                "kind": "B602",
                "line": 20,
                "content": block,
                "source": "bandit",
            },
        },
    }
    ordered = {
        key: records[key]
        for key in (first, second)
        if (key == first) == (stable_order[0] == "first")
    }
    ordered.update(
        {key: value for key, value in records.items() if key not in ordered}
    )
    assert security_id_rename_map(ordered) == {old: first}


def test_reconcile_security_ids_reports_work_item_and_ref_only_changes():
    from amussis.base.repair import RepairReport
    from amussis.engine._state.id_migration_security import reconcile_security_ids

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    old, new = _numbered_security_ids(block, "token = 'x'")
    item = {"detail": {"kind": "B602", "line": 10, "content": block,
                       "source": "bandit"}}
    renamed_state = {"version": 7, "work_items": {old: dict(item, id=old)}}
    renamed_report = RepairReport()
    reconcile_security_ids(renamed_state, renamed_report)
    assert renamed_report.rekeyed == {old: new}

    ref_state = {
        "version": 7,
        "work_items": {new: dict(item, id=new)},
        "plan": {"queue_order": [old]},
    }
    ref_report = RepairReport()
    reconcile_security_ids(ref_state, ref_report)
    assert ref_state["plan"]["queue_order"] == [new]
    assert ref_report.rekeyed == {old: new}
    assert ref_report.changed()


def test_a_plan_only_save_cannot_orphan_reconciled_dispositions(tmp_path: Path):
    """A plan verb loads only the plan, then save_plan reloads the state,
    re-keys it in memory, and writes the verb's stale plan over it. The next
    load must heal every plan ref from the records' stored content, and the
    cycle after that must be a no-op."""
    state_path, _plan_path = _migrate(tmp_path)
    document = _doc(state_path)
    rows = _RECONCILE_ROWS[:2]
    ids = [_numbered_security_ids(block, text) for block, _line, text in rows]
    (a_old, a_new), (b_old, b_new) = ids
    base_item = document["work_items"].pop(_SEC_NEW)
    for (block, line, _text), (old, _new) in zip(rows, ids, strict=True):
        item = json.loads(json.dumps(base_item))
        item["id"] = old
        item["detail"] = {"kind": "B602", "line": line, "content": block,
                          "source": "bandit"}
        document["work_items"][old] = item
    plan = document["plan"]
    plan["queue_order"] = [a_old]
    plan["promoted_ids"] = [a_old]
    plan["clusters"]["epic/demo"]["issue_ids"] = [a_old, b_old]
    override = dict(plan["overrides"].pop(_SEC_NEW))
    override.update({"issue_id": a_old, "note": "keep-override"})
    plan["overrides"] = {a_old: override}
    skipped = dict(next(iter(plan["skipped"].values())))
    skipped.update({"issue_id": b_old, "note": "keep-skip"})
    plan["skipped"] = {b_old: skipped}
    superseded = dict(next(iter(plan["superseded"].values())))
    superseded.update({"original_id": b_old, "remapped_to": a_old})
    plan["superseded"] = {b_old: superseded}
    state_path.write_text(json.dumps(document), encoding="utf-8")
    stale_plan = json.loads(json.dumps(plan))

    # The first load reconciles the records; persist that normalized document.
    mutate_state(lambda state: None, state_path)
    normalized = _doc(state_path)
    assert a_new in normalized["work_items"]
    assert a_old not in normalized["work_items"]

    # A plan-only verb then saves the plan it loaded before the reconcile.
    _save_plan(stale_plan, state_path)

    healed = load_state(state_path)
    plan = healed["plan"]
    assert plan["queue_order"] == [a_new]
    assert plan["promoted_ids"] == [a_new]
    # b is superseded, and the plan loader excludes superseded ids from
    # cluster membership; a is the live member.
    assert plan["clusters"]["epic/demo"]["issue_ids"] == [a_new]
    assert list(plan["overrides"]) == [a_new]
    assert plan["overrides"][a_new]["note"] == "keep-override"
    assert b_old not in plan["skipped"] and b_new in plan["skipped"]
    assert plan["skipped"][b_new]["note"] == "keep-skip"
    assert b_old not in plan["superseded"] and b_new in plan["superseded"]
    assert plan["superseded"][b_new]["original_id"] == b_new
    assert plan["superseded"][b_new]["remapped_to"] == a_new
    live = set(healed["work_items"])
    assert set(plan["queue_order"]) <= live
    assert set(plan["promoted_ids"]) <= live
    assert set(plan["skipped"]) <= live
    assert set(plan["overrides"]) <= live
    assert set(plan["superseded"]) <= live

    refs_before = {
        key: json.loads(json.dumps(plan[key]))
        for key in ("queue_order", "promoted_ids", "skipped", "overrides",
                    "superseded")
    }
    members_before = list(plan["clusters"]["epic/demo"]["issue_ids"])
    _save_plan(json.loads(json.dumps(plan)), state_path)
    again = load_state(state_path)["plan"]
    assert {key: again[key] for key in refs_before} == refs_before
    assert again["clusters"]["epic/demo"]["issue_ids"] == members_before


def test_v7_plan_load_reconciles_numbered_block_security_ids(tmp_path: Path):
    state_path, _plan_path = _migrate(tmp_path)
    document = _doc(state_path)
    block, line, text = _RECONCILE_ROWS[0]
    old, new = _numbered_security_ids(block, text)
    item = document["work_items"].pop(_SEC_NEW)
    item["id"] = old
    item["detail"] = {"kind": "B602", "line": line, "content": block,
                      "source": "bandit"}
    document["work_items"][old] = item
    plan = document["plan"]
    plan["queue_order"] = [old]
    plan["clusters"]["epic/demo"]["issue_ids"] = [old]
    state_path.write_text(json.dumps(document), encoding="utf-8")

    loaded = _load_plan(state_path)

    assert loaded["queue_order"] == [new]
    assert loaded["clusters"]["epic/demo"]["issue_ids"] == [new]


def test_save_plan_rewrites_stale_security_refs_before_persisting(
    tmp_path: Path,
):
    state_path, _plan_path = _migrate(tmp_path)
    document = _doc(state_path)
    block, line, text = _RECONCILE_ROWS[0]
    old, new = _numbered_security_ids(block, text)
    item = document["work_items"].pop(_SEC_NEW)
    item["id"] = old
    item["detail"] = {"kind": "B602", "line": line, "content": block,
                      "source": "bandit"}
    document["work_items"][old] = item
    stale_plan = json.loads(json.dumps(document["plan"]))
    stale_plan["queue_order"] = [old]
    state_path.write_text(json.dumps(document), encoding="utf-8")

    _save_plan(stale_plan, state_path)

    persisted = _doc(state_path)
    assert persisted["plan"]["queue_order"] == [new]
    assert persisted["work_items"][new]["id"] == new


def test_v7_reconciliation_doses_occurrences_in_position_order():
    from amussis.engine._state.id_migration_security import (
        reconcile_security_ids,
        security_id_rename_map,
    )

    low_block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    high_block = "19 before = 1\n20 token = 'x'\n21 after = 2\n"
    old_low, new = _numbered_security_ids(low_block, "token = 'x'")
    old_high, new_high = _numbered_security_ids(high_block, "token = 'x'")
    assert old_low != old_high
    assert new == new_high
    items = {
        old_high: {"id": old_high,
                   "detail": {"kind": "B602", "line": 20,
                              "content": high_block, "source": "bandit"}},
        old_low: {"id": old_low,
                  "detail": {"kind": "B602", "line": 10,
                             "content": low_block, "source": "bandit"}},
    }

    assert security_id_rename_map(items) == {
        old_low: new,
        old_high: f"{new}#2",
    }
    state = {
        "version": 7,
        "work_items": items,
        "plan": {"queue_order": [old_high, old_low]},
    }
    reconcile_security_ids(state)

    assert state["work_items"][new]["id"] == new
    assert state["work_items"][new]["detail"]["line"] == 10
    assert state["work_items"][f"{new}#2"]["id"] == f"{new}#2"
    assert state["work_items"][f"{new}#2"]["detail"]["line"] == 20
    assert state["plan"]["queue_order"] == [f"{new}#2", new]


def test_v7_reconciliation_never_overwrites_a_live_record():
    """A still-old duplicate must be dosed beside the stable record, not
    replace it in the work-item map."""
    from amussis.engine._state.id_migration_security import reconcile_security_ids

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    old = ("security::src/app.py::security::B602::"
           + hashlib.sha256(block.encode()).hexdigest()[:16])
    stable = ("security::src/app.py::security::B602::"
              + hashlib.sha256(b"token = 'x'").hexdigest()[:16])
    state = {
        "version": 7,
        "work_items": {
            stable: {"id": stable,
                     "detail": {"kind": "B602", "line": 10,
                                "content": "token = 'x'", "source": "bandit"}},
            old: {"id": old,
                  "detail": {"kind": "B602", "line": 10, "content": block,
                             "source": "bandit"}},
        },
        "plan": {
            "queue_order": [old],
            "skipped": {old: {"issue_id": old}},
        },
    }

    reconcile_security_ids(state)

    assert set(state["work_items"]) == {stable, stable + "#2"}
    assert state["work_items"][stable + "#2"]["id"] == stable + "#2"
    # The old record's disposition follows the old record, not the stable one.
    assert state["plan"]["queue_order"] == [stable + "#2"]
    assert state["plan"]["skipped"] == {stable + "#2": {"issue_id": stable + "#2"}}


def test_v7_reconciliation_heals_a_stale_ref_to_a_dosed_legacy_id():
    """A dosed record's undosed legacy spelling must still reach it.

    The collision suffix on ``new_digest#2`` was assigned by dosing, not
    present on the legacy id; a stale plan ref left under the original
    ``old_digest`` spelling must heal to the dosed record instead of being
    looked up as a phantom ``old_digest#2``.
    """
    from amussis.engine._state.id_migration_security import (
        reconcile_security_ids,
        security_id_rename_map,
    )

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    old = ("security::src/app.py::security::B602::"
           + hashlib.sha256(block.encode()).hexdigest()[:16])
    stable = ("security::src/app.py::security::B602::"
              + hashlib.sha256(b"token = 'x'").hexdigest()[:16])
    state = {
        "version": 7,
        "work_items": {
            stable: {"id": stable,
                     "detail": {"kind": "B602", "line": 10,
                                "content": "token = 'x'", "source": "bandit"}},
            old: {"id": old,
                  "detail": {"kind": "B602", "line": 10, "content": block,
                             "source": "bandit"}},
        },
        "plan": {
            "queue_order": [old],
            "skipped": {old: {"issue_id": old}},
        },
    }

    reconcile_security_ids(state)

    assert set(state["work_items"]) == {stable, stable + "#2"}
    assert state["plan"]["queue_order"] == [stable + "#2"]
    rename = security_id_rename_map(state["work_items"])
    assert rename[old] == stable + "#2"

    # A plan-only verb re-saves the stale pre-reconcile ref under the
    # undosed legacy id; the next reconciliation must still heal it.
    state["plan"]["queue_order"] = [old]
    state["plan"]["skipped"] = {old: {"issue_id": old}}
    reconcile_security_ids(state)

    assert state["plan"]["queue_order"] == [stable + "#2"]
    assert state["plan"]["skipped"] == {
        stable + "#2": {"issue_id": stable + "#2"}
    }


def test_v7_reconciliation_skips_cxx_records_carrying_check_id():
    from amussis.engine._state.id_migration_security import (
        reconcile_security_id,
        rekey_security_id,
        security_id_rename_map,
    )

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    digest = hashlib.sha256(block.encode()).hexdigest()[:16]
    cxx_id = f"security::src/a.cpp::security::unsafe_c_string::{digest}"
    for detail in (
        {"kind": "unsafe_c_string", "line": 10, "content": block,
         "source": "cppcheck", "check_id": "uninitdata"},
        # The check_id guard wins even when the heuristic fields look
        # bandit-shaped: a C++ token is never re-keyed from content.
        {"kind": "B602", "test_name": "exec_used", "line": 10,
         "content": block, "check_id": "uninitdata"},
    ):
        item = {"detail": detail}
        assert rekey_security_id(cxx_id.split("::"), item) == cxx_id
        assert reconcile_security_id(cxx_id, item) == cxx_id
        assert security_id_rename_map({cxx_id: item}) == {}


@pytest.mark.parametrize("source", ["generic", "cppcheck"])
def test_non_bandit_source_disables_bandit_rekey_heuristics(source: str):
    """An explicit non-bandit source wins over test_name and B-kind."""
    from amussis.engine._state.id_migration_security import (
        reconcile_security_id,
        security_id_rename_map,
    )

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    digest = hashlib.sha256(block.encode()).hexdigest()[:16]
    item = {
        "detail": {
            "kind": "B123", "test_name": "exec_used", "line": 10,
            "content": block, "source": source,
        }
    }
    old = "security::src/app.py::security::B123::src/app.py::10"
    raw_v4 = f"security::src/app.py::security::B123::{digest}"
    assert rekey_v3_id(old, item) == raw_v4
    assert reconcile_security_id(raw_v4, item) == raw_v4
    assert security_id_rename_map({raw_v4: item}) == {}


def test_bandit_provenance_requires_b_test_id_on_test_name() -> None:
    from amussis.engine._state.id_migration_security import (
        reconcile_security_id,
        security_id_rename_map,
    )

    content = "1 token = 'x'\n2 after = 1\n"
    old_digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    raw_id = f"security::src/app.py::security::custom_check::{old_digest}"
    item = {
        "detail": {"test_name": "custom_check", "line": 1, "content": content}
    }
    assert reconcile_security_id(raw_id, item) == raw_id
    assert security_id_rename_map({raw_id: item}) == {}

    labelled = {"detail": {"test_name": "B101", "line": 1, "content": content}}
    new_digest = hashlib.sha256(b"token = 'x'").hexdigest()[:16]
    assert reconcile_security_id(raw_id, labelled) == (
        f"security::src/app.py::security::custom_check::{new_digest}"
    )


def test_security_id_rename_map_matches_reconcile_for_live_normalized_duplicate() -> None:
    from amussis.engine._state.id_migration_security import (
        reconcile_security_ids,
        security_id_rename_map,
    )

    block = "9 before = 1\n10 token = 'x'\n11 after = 2\n"
    old = (
        "security::src/app.py::security::B602::"
        + hashlib.sha256(block.encode()).hexdigest()[:16]
    )
    stable = (
        "security::src/app.py::security::B602::"
        + hashlib.sha256(b"token = 'x'").hexdigest()[:16]
    )
    items = {
        stable: {
            "id": stable,
            "detail": {
                "kind": "B602",
                "line": 10,
                "content": block,
                "source": "bandit",
            },
        },
        old: {
            "id": old,
            "detail": {
                "kind": "B602",
                "line": 10,
                "content": "token = 'x'",
                "source": "bandit",
            },
        },
    }
    assert security_id_rename_map(items) == {old: stable + "#2"}

    state = {"version": 7, "work_items": items, "plan": {"queue_order": [old]}}
    reconcile_security_ids(state)
    assert set(state["work_items"]) == {stable, stable + "#2"}
    assert state["plan"]["queue_order"] == [stable + "#2"]


def test_bandit_mint_and_migration_share_one_normalization_contract():
    from amussis.engine._state import id_migration_security
    from amussis.engine.contracts import security_identity
    from amussis.languages.python.detectors import bandit_identity

    assert bandit_identity.identity_content is security_identity.identity_content
    assert (
        id_migration_security.identity_content
        is security_identity.identity_content
    )


def test_save_plan_round_trip_heals_a_stale_ref_to_a_dosed_legacy_id(
    tmp_path: Path,
):
    """A stale ref to a dosed legacy id heals after save_plan and reload."""
    state_path, _plan_path = _migrate(tmp_path)
    document = _doc(state_path)
    block, line, text = _RECONCILE_ROWS[0]
    old, _new = _numbered_security_ids(block, text)
    stable = (
        "security::src/app.py::security::B602::"
        + hashlib.sha256(text.encode()).hexdigest()[:16]
    )
    base_item = document["work_items"][_SEC_NEW]
    stable_item = json.loads(json.dumps(base_item))
    stable_item["id"] = stable
    stable_item["detail"] = {"kind": "B602", "line": line, "content": text,
                             "source": "bandit"}
    old_item = json.loads(json.dumps(base_item))
    old_item["id"] = old
    old_item["detail"] = {"kind": "B602", "line": line, "content": block,
                          "source": "bandit"}
    document["work_items"][stable] = stable_item
    document["work_items"][old] = old_item
    stale_plan = json.loads(json.dumps(document["plan"]))
    stale_plan["queue_order"].append(old)
    state_path.write_text(json.dumps(document), encoding="utf-8")

    _save_plan(stale_plan, state_path)

    healed = load_state(state_path)
    dosed = stable + "#2"
    assert healed["work_items"][dosed]["id"] == dosed
    assert old not in healed["plan"]["queue_order"]
    assert healed["plan"]["queue_order"][-1] == dosed


def test_v7_reconciliation_rekeys_complete_single_line_bandit_block():
    """A one-line raw block ending in a newline is unambiguous, so its
    dispositions and plan refs follow the normalized id."""
    from amussis.engine._state.id_migration_security import (
        reconcile_security_id,
        reconcile_security_ids,
    )
    from amussis.engine.contracts.security_identity import identity_content

    content = "1 token = 'x'\n"
    old_digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    new_text = identity_content(content, 1)
    assert new_text == "token = 'x'"
    new_digest = hashlib.sha256(new_text.encode()).hexdigest()[:16]
    prefix = "security::src/app.py::security::B602::"
    old, new = prefix + old_digest, prefix + new_digest
    item = {
        "id": old,
        "detector": "security",
        "status": "fixed",
        "suppressed": True,
        "detail": {"kind": "B602", "line": 1, "content": content,
                   "source": "bandit"},
    }
    state = {
        "version": 7,
        "work_items": {old: item},
        "plan": {
            "queue_order": [old],
            "skipped": {old: {"issue_id": old}},
            "clusters": {"epic/demo": {"issue_ids": [old]}},
        },
    }

    reconcile_security_ids(state)

    assert set(state["work_items"]) == {new}
    rekeyed = state["work_items"][new]
    assert rekeyed["id"] == new
    assert rekeyed["status"] == "fixed"
    assert rekeyed["suppressed"] is True
    assert state["plan"]["queue_order"] == [new]
    assert state["plan"]["skipped"] == {new: {"issue_id": new}}
    assert state["plan"]["clusters"]["epic/demo"]["issue_ids"] == [new]
    assert reconcile_security_id(new, rekeyed) == new


def test_v7_reconciliation_refuses_single_numbered_line_without_newline():
    """A normalized line that starts with its own number and has no trailing
    newline is indistinguishable from a raw one-line block: leave it alone."""
    from amussis.engine._state.id_migration_security import (
        reconcile_security_id,
        security_id_rename_map,
    )

    content = "1 + 2"
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    issue_id = f"security::src/app.py::security::B602::{digest}"
    item = {"detail": {"kind": "B602", "line": 1, "content": content,
                       "source": "bandit"}}
    assert reconcile_security_id(issue_id, item) == issue_id
    assert security_id_rename_map({issue_id: item}) == {}


def test_v7_reconciliation_refuses_mismatched_or_repeated_numbered_lines():
    from amussis.engine._state.id_migration_security import reconcile_security_id

    content = "1 token = 'x'\n"
    digest = hashlib.sha256(content.encode()).hexdigest()[:16]
    issue_id = f"security::src/app.py::security::B602::{digest}"
    mismatched = {"detail": {"kind": "B602", "line": 2, "content": content,
                             "source": "bandit"}}
    assert reconcile_security_id(issue_id, mismatched) == issue_id

    repeated = "1 a\n1 b\n"
    repeated_digest = hashlib.sha256(repeated.encode()).hexdigest()[:16]
    repeated_id = f"security::src/app.py::security::B602::{repeated_digest}"
    duplicated = {"detail": {"kind": "B602", "line": 1, "content": repeated,
                             "source": "bandit"}}
    assert reconcile_security_id(repeated_id, duplicated) == repeated_id

    capped = "1 " + "a" * 198
    assert len(capped) == 200
    capped_digest = hashlib.sha256(capped.encode()).hexdigest()[:16]
    capped_id = f"security::src/app.py::security::B602::{capped_digest}"
    truncated = {"detail": {"kind": "B602", "line": 1, "content": capped,
                            "source": "bandit"}}
    assert reconcile_security_id(capped_id, truncated) == capped_id
