"""Typed operator verdicts on ``plan resolve``: the corroboration gate.

A ``fixed``/``false_positive`` verdict is typed input, not a free-text
status: it requires the exact ``strict-is-corroborated`` reason token,
normalizes kebab/snake spellings to the canonical snake_case status,
and still earns no strict credit until a covering scan corroborates
the disappearance. Invalid presets (wrong case, merger outcome names,
misspelled reasons) exit 2 before anything is touched, caller-stamped
reconciliation evidence is rejected as injection, and
``plan apply`` payloads carrying hidden verdict/evidence fields
complete nothing.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis import state as state_mod
from amussis.engine._plan.operations.apply_payload import validate_apply_payload
from amussis.engine.plan_state import (
    empty_plan,
    load_plan,
    plan_path_for_state,
    save_plan,
)
from amussis.state import empty_state, ensure_state_defaults, make_issue, save_state

REPO_ROOT = Path(__file__).resolve().parents[4]
_NOTE = "Reviewed the finding against the fixture evidence"
_ATTEST = "I did the work described in the note and checked the result."


def _seed_project(tmp_path: Path) -> tuple[Path, Path, str, str]:
    state = empty_state()
    issues = [
        make_issue(
            "dict_keys",
            "src/sample.py",
            f"dead_write::settings::{name}",
            tier=3,
            confidence="medium",
            summary=f"Synthetic field {name}",
        )
        for name in ("field", "field_extra")
    ]
    target, sibling = (issue["id"] for issue in issues)
    for issue in issues:
        state["work_items"][issue["id"]] = issue
    state["potentials"] = {"python": {"dict_keys": 100}}
    state["scan_metadata"]["python"] = {
        "scan_path": ".",
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_count": 1,
        "deferred_scans_since_boundary": 0,
        "last_deferred_scan": None,
    }
    ensure_state_defaults(state)
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "state.json"
    save_state(state, state_path)
    plan = empty_plan()
    plan["queue_order"] = [target, sibling]
    plan_path = plan_path_for_state(state_path)
    save_plan(plan, plan_path)
    (state_dir / "config.json").write_text(
        json.dumps({"generate_scorecard": False, "commit_tracking_enabled": False}),
        encoding="utf-8",
    )
    return state_path, plan_path, target, sibling


def _run_cli(
    tmp_path: Path, *args: str, timeout: int = 60
) -> subprocess.CompletedProcess:
    environment = dict(os.environ)
    environment["PYTHONPATH"] = (
        str(REPO_ROOT) + os.pathsep + environment.get("PYTHONPATH", "")
    )
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PATH"] = (
        str(Path(sys.executable).parent) + os.pathsep + environment.get("PATH", "")
    )
    return subprocess.run(
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=tmp_path,
        env=environment,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _load_item(state_path: Path, issue_id: str) -> dict:
    return state_mod.load_state(state_path)["work_items"][issue_id]


class TestTypedVerdictGate:
    @pytest.mark.parametrize("verdict", ["fixed", "false_positive", "false-positive"])
    def test_verdict_without_reason_exits_2(self, tmp_path, verdict):
        state_path, _, target, _ = _seed_project(tmp_path)
        result = _run_cli(
            tmp_path,
            "--lang",
            "python",
            "plan",
            "resolve",
            target,
            "--verdict",
            verdict,
            "--note",
            _NOTE,
            "--attest",
            _ATTEST,
            "--force-resolve",
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert "strict" in (result.stdout + result.stderr)
        assert _load_item(state_path, target)["status"] == "open"

    @pytest.mark.parametrize(
        "verdict,reason",
        [
            ("FIXED", "strict-is-corroborated"),
            ("auto_resolved", "strict-is-corroborated"),
            ("fixed", "Strict-Is-Corroborated"),
            ("fixed", "strict-is-corroborated "),
            ("fixed", "because I said so"),
            ("wontfix", "strict-is-corroborated"),
        ],
    )
    def test_invalid_verdict_or_reason_exits_2(self, tmp_path, verdict, reason):
        state_path, _, target, _ = _seed_project(tmp_path)
        result = _run_cli(
            tmp_path,
            "--lang",
            "python",
            "plan",
            "resolve",
            target,
            "--verdict",
            verdict,
            "--verdict-reason",
            reason,
            "--note",
            _NOTE,
            "--attest",
            _ATTEST,
            "--force-resolve",
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert _load_item(state_path, target)["status"] == "open"

    def test_reason_without_verdict_exits_2(self, tmp_path):
        state_path, _, target, _ = _seed_project(tmp_path)
        result = _run_cli(
            tmp_path,
            "--lang",
            "python",
            "plan",
            "resolve",
            target,
            "--verdict-reason",
            "strict-is-corroborated",
            "--note",
            _NOTE,
            "--attest",
            _ATTEST,
            "--force-resolve",
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert _load_item(state_path, target)["status"] == "open"

    @pytest.mark.parametrize(
        "verdict,reason",
        [
            ("false-positive", "strict-is-corroborated"),
            ("false_positive", "strict_is_corroborated"),
        ],
    )
    def test_false_positive_spellings_normalize(self, tmp_path, verdict, reason):
        state_path, _, target, _ = _seed_project(tmp_path)
        result = _run_cli(
            tmp_path,
            "--lang",
            "python",
            "plan",
            "resolve",
            target,
            "--verdict",
            verdict,
            "--verdict-reason",
            reason,
            "--note",
            _NOTE,
            "--attest",
            _ATTEST,
            "--force-resolve",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        item = _load_item(state_path, target)
        assert item["status"] == "false_positive"
        assert item.get("resolution_kind") is None
        attestation = item["resolution_attestation"]
        assert attestation["scan_verified"] is False
        assert attestation["verdict_reason"] == "strict_is_corroborated"

    def test_fixed_verdict_charges_strict_until_corroborated(self, tmp_path):
        state_path, _, target, _ = _seed_project(tmp_path)
        result = _run_cli(
            tmp_path,
            "--lang",
            "python",
            "plan",
            "resolve",
            target,
            "--verdict",
            "fixed",
            "--verdict-reason",
            "strict-is-corroborated",
            "--note",
            _NOTE,
            "--attest",
            _ATTEST,
            "--force-resolve",
        )
        assert result.returncode == 0, result.stdout + result.stderr
        item = _load_item(state_path, target)
        assert item["status"] == "fixed"
        assert item["resolution_attestation"]["scan_verified"] is False
        snapshot = state_mod.score_snapshot(state_mod.load_state(state_path))
        assert snapshot.strict == snapshot.verified
        assert snapshot.strict < 100.0
        assert snapshot.overall > snapshot.strict

    def test_durable_skip_false_positive_needs_no_verdict_reason(self, tmp_path):
        state_path, plan_path, target, _ = _seed_project(tmp_path)
        result = _run_cli(
            tmp_path,
            "--lang",
            "python",
            "plan",
            "skip",
            target,
            "--false-positive",
            "--note",
            _NOTE,
            "--attest",
            _ATTEST,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert _load_item(state_path, target)["status"] == "false_positive"
        saved_plan = load_plan(plan_path)
        assert saved_plan["skipped"][target]["kind"] == "false_positive"


class TestPlanApplyHiddenVerdicts:
    def test_payload_entry_hidden_verdict_fields_rejected(self, tmp_path):
        state_path, plan_path, target, _ = _seed_project(tmp_path)
        state_before = state_path.read_text(encoding="utf-8")
        plan_before = plan_path.read_text(encoding="utf-8")
        payload = {
            "schema_version": 1,
            "actions": [
                {
                    "action": "defer",
                    "ids": [target],
                    "verdict": "fixed",
                    "verdict_reason": "strict-is-corroborated",
                    "resolution_kind": "scan_corroborated",
                    "scan_verified": True,
                }
            ],
        }
        payload_path = tmp_path / "payload.json"
        payload_path.write_text(json.dumps(payload), encoding="utf-8")
        result = _run_cli(
            tmp_path, "--lang", "python", "plan", "apply", str(payload_path)
        )
        assert result.returncode == 2, result.stdout + result.stderr
        assert state_path.read_text(encoding="utf-8") == state_before
        assert plan_path.read_text(encoding="utf-8") == plan_before

    @pytest.mark.parametrize(
        "extra",
        [
            {"verdict": "false_positive"},
            {"resolution_kind": "file_deleted"},
            {"status": "fixed"},
            {"duplicate_of": "other::x"},
        ],
    )
    def test_validate_payload_rejects_each_hidden_field(self, extra):
        entry = {"action": "queue", "ids": ["x"], "position": "top", **extra}
        violations = validate_apply_payload({"schema_version": 1, "actions": [entry]})
        assert violations
        assert any(next(iter(extra)) in violation for violation in violations)


class TestEngineBatchValidation:
    def _state_with_issue(self):
        state = empty_state()
        issue = make_issue(
            "dict_keys",
            "src/sample.py",
            "dead_write::settings::a",
            tier=3,
            confidence="medium",
            summary="Synthetic",
        )
        state["work_items"][issue["id"]] = issue
        ensure_state_defaults(state)
        return state, issue["id"]

    @pytest.mark.parametrize(
        "bad_status",
        [True, 1, {"status": "fixed"}, ["fixed"], "FIXED", "auto_resolved", "bogus"],
    )
    def test_invalid_status_fails_closed_without_mutation(self, bad_status):
        state, issue_id = self._state_with_issue()
        before = copy.deepcopy(state)
        with pytest.raises(ValueError):
            state_mod.resolve_issue_ids(
                state, [issue_id], bad_status, note="n", attestation="a"
            )
        assert state == before

    def test_kebab_false_positive_batch_normalizes(self):
        state, issue_id = self._state_with_issue()
        resolved = state_mod.resolve_issue_ids(
            state,
            [issue_id],
            "false-positive",
            note="n",
            attestation="a",
            verdict_reason="strict-is-corroborated",
        )
        assert resolved == [issue_id]
        item = state["work_items"][issue_id]
        assert item["status"] == "false_positive"
        assert item["resolution_attestation"]["verdict_reason"] == (
            "strict_is_corroborated"
        )
        assert item["resolution_attestation"]["scan_verified"] is False

    def test_invalid_verdict_reason_batch_fails_closed(self):
        state, issue_id = self._state_with_issue()
        before = copy.deepcopy(state)
        with pytest.raises(ValueError):
            state_mod.resolve_issue_ids(
                state,
                [issue_id],
                "fixed",
                note="n",
                attestation="a",
                verdict_reason="trust me",
            )
        assert state == before


def _prepare_verdict_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    app_py = project / "src" / "app.py"
    app_py.write_text(
        '"""Small fixture module."""\n'
        "import math\n"
        "\n"
        "\n"
        "def compute(value):\n"
        "    return value + 1\n",
        encoding="utf-8",
    )
    (project / "pyproject.toml").write_text(
        '[project]\nname = "verdict-fixture"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    return project, app_py


def _run_verdict_scan(project: Path) -> subprocess.CompletedProcess:
    return _run_cli(
        project,
        "scan",
        "--lang",
        "python",
        "--path",
        ".",
        "--state",
        ".amussis/state.json",
        "--skip-slow",
        "--no-badge",
        timeout=240,
    )


def _unused_issue_target(state: dict) -> str:
    unused_ids = [
        issue_id
        for issue_id, issue in state["work_items"].items()
        if issue.get("detector") == "unused" and issue.get("status") == "open"
    ]
    assert unused_ids, "the real scan must publish the unused-import finding"
    return unused_ids[0]


def _resolve_fixed_verdict(
    project: Path, target: str
) -> subprocess.CompletedProcess:
    return _run_cli(
        project,
        "--lang",
        "python",
        "plan",
        "resolve",
        target,
        "--verdict",
        "fixed",
        "--verdict-reason",
        "strict-is-corroborated",
        "--note",
        "Removed the unused import.",
        "--attest",
        "I removed the unused import from the module.",
        "--force-resolve",
        timeout=120,
    )


def _remove_unused_import(app_py: Path) -> None:
    app_py.write_text(
        '"""Small fixture module."""\n'
        "\n"
        "\n"
        "def compute(value):\n"
        "    return value + 1\n",
        encoding="utf-8",
    )


class TestRealScanCorroboration:
    """End to end on a tmp project: verdict first, corroboration later.

    The scan, the resolve and the rescan all run through the real CLI
    in a subprocess against a one-file Python project. Strict credit
    must not move at the verdict; it moves only when the rescan
    actually covers the detector and confirms the finding is gone.
    """

    def test_fixed_verdict_waits_for_covering_rescan(self, tmp_path):
        project, app_py = _prepare_verdict_project(tmp_path)
        state_path = project / ".amussis" / "state.json"

        scan = _run_verdict_scan(project)
        assert scan.returncode == 0, scan.stdout + scan.stderr
        state = state_mod.load_state(state_path)
        target = _unused_issue_target(state)
        before = state_mod.score_snapshot(state)
        assert before.strict < 100.0

        resolved = _resolve_fixed_verdict(project, target)
        assert resolved.returncode == 0, resolved.stdout + resolved.stderr
        state = state_mod.load_state(state_path)
        item = state["work_items"][target]
        assert item["status"] == "fixed"
        assert item["resolution_attestation"]["scan_verified"] is False
        assert item["resolution_attestation"]["verdict_reason"] == (
            "strict_is_corroborated"
        )
        after_verdict = state_mod.score_snapshot(state)
        assert after_verdict.strict == after_verdict.verified
        assert after_verdict.strict == pytest.approx(before.strict)

        _remove_unused_import(app_py)
        rescan = _run_verdict_scan(project)
        assert rescan.returncode == 0, rescan.stdout + rescan.stderr
        state = state_mod.load_state(state_path)
        item = state["work_items"][target]
        assert item["resolution_attestation"]["scan_verified"] is True
        after_scan = state_mod.score_snapshot(state)
        assert after_scan.strict == after_scan.verified
        assert after_scan.strict > after_verdict.strict
