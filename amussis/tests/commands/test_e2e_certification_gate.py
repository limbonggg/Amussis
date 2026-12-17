"""End-to-end certification gate behavior on a tiny clean repository.

The scan runs through a child bridge that replaces only external tool seams
(ruff, bandit, import-linter, jscpd) with deterministic clean runs, so the
result does not depend on tools installed on the host. Status, check and next
then exercise the real CLI parser, handlers and state persistence.
"""

from __future__ import annotations

import json
from pathlib import Path

from amussis.engine.contracts.issues import make_issue
from amussis.state_io import empty_state, save_state
from amussis.state_scoring import recompute_stats
from amussis.tests._cli_harness import (
    invoke_cli,
    loads_single_json,
    make_consumer_project,
    read_json,
    run_child_python,
    state_file,
)
_CLEAN_SCAN_BRIDGE = r"""
import sys
from pathlib import Path

from amussis.cli import main as cli_main
from amussis.engine.detectors import jscpd_adapter
from amussis.engine.detectors.jscpd_adapter import JscpdResult
from amussis.languages._framework.base import (
    shared_phases_prefetch,
    shared_phases_review,
)
from amussis.languages.python import _security, phases_quality
from amussis.languages.python.detectors import import_linter_adapter, unused
from amussis.languages.python.detectors.bandit_adapter import (
    BanditRunStatus,
    BanditScanResult,
)
from amussis.languages.python.detectors.ruff_cli import RuffReport
from amussis.languages.python.detectors.ruff_smells import RuffSmellsResult


def _python_files(path):
    return len(list(Path(path).resolve().rglob("*.py")))


def _unused_clean(path, category="all"):
    return [], _python_files(path), None


def _ruff_clean(_path):
    return RuffSmellsResult(entries=[], report=RuffReport("ran", diagnostics=[]))


def _bandit_clean(files, _zone_map=None, **_kwargs):
    return BanditScanResult(
        entries=[],
        files_scanned=len(files),
        status=BanditRunStatus(state="ok"),
    )


def _import_linter_clean(_path):
    return import_linter_adapter.ImportLinterResult(
        entries=[],
        status=import_linter_adapter.ImportLinterRunStatus("ran"),
    )


def _jscpd_clean(_path):
    return JscpdResult(entries=[])


unused.detect_unused_result = _unused_clean
phases_quality.detect_with_ruff_smells_result = _ruff_clean
_security.detect_with_bandit_files = _bandit_clean
_security._bandit_available = lambda: True
import_linter_adapter.detect_with_import_linter_result = _import_linter_clean
jscpd_adapter.detect_with_jscpd_result = _jscpd_clean
shared_phases_review.detect_with_jscpd_result = _jscpd_clean
shared_phases_prefetch.detect_with_jscpd_result = _jscpd_clean

sys.argv = ["amussis", *sys.argv[1:]]
cli_main()
"""


def _scan_clean(tmp_path: Path, root: Path) -> None:
    result = run_child_python(
        tmp_path,
        root,
        _CLEAN_SCAN_BRIDGE,
        "scan",
        "--lang",
        "python",
        "--path",
        ".",
        "--no-badge",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _blocker_codes(blockers: list[dict]) -> set[str]:
    return {str(blocker.get("code")) for blocker in blockers}


def _state_dir_snapshot(state_dir: Path) -> dict[str, bytes]:
    """Every state file's bytes.

    ``progression.jsonl`` is the command-attempt observability log the CLI
    appends for every command, so it is not part of the state under judgment.
    """
    return {
        path.name: path.read_bytes()
        for path in sorted(state_dir.iterdir())
        if path.name != "progression.jsonl"
    }


def test_clean_scan_status_reports_mechanical_score_and_uncertified_gate(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path)
    _scan_clean(tmp_path, root)

    saved = read_json(state_file(root))
    assert saved["work_items"] == {}
    assert saved["strict_score"] == 100.0

    code, out, err = invoke_cli(
        monkeypatch, capsys, root, ["status", "--json"]
    )
    assert code == 0, out + err
    payload = loads_single_json(out)
    assert payload["objective_score"] == 100.0
    assert payload["strict_score"] == 100.0

    certification = payload["certification"]
    assert certification["status"] == "uncertified"
    assert certification["certified"] is False
    assert "subjective_review_missing" in _blocker_codes(
        certification["blockers"]
    )

    strict_target = payload["strict_target"]
    assert strict_target["current"] == 100.0
    assert strict_target["met"] is False
    assert strict_target["certified"] is False
    assert "subjective_review_missing" in _blocker_codes(
        strict_target["blockers"]
    )


def test_check_gates_clean_repo_by_policy(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path)
    _scan_clean(tmp_path, root)

    code, out, err = invoke_cli(monkeypatch, capsys, root, ["check"])
    assert code == 3, out + err

    code, out, err = invoke_cli(
        monkeypatch, capsys, root, ["check", "--policy", "mechanical-only"]
    )
    assert code == 0, out + err


def test_check_through_cli_refuses_pending_siblings_without_writing(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path, name="legacy-siblings")
    _scan_clean(tmp_path, root)
    state_dir = root / ".amussis"
    (state_dir / "state.json").rename(state_dir / "state-python.json")
    before = _state_dir_snapshot(state_dir)

    code, out, err = invoke_cli(
        monkeypatch, capsys, root, ["check", "--policy", "mechanical-only"]
    )

    assert code == 3, out + err
    assert "pending consolidation" in err
    assert _state_dir_snapshot(state_dir) == before


def test_tampered_stored_strict_score_cannot_flip_status_check_or_next(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path, name="tampered")
    monkeypatch.chdir(root)
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))

    state = empty_state()
    timestamp = "2026-01-01T00:00:00+00:00"
    state["last_scan"] = timestamp
    state["scan_count"] = 1
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 1,
            "last_scan": timestamp,
            "scan_path": ".",
        },
    }
    state["potentials"] = {
        "python": {
            "unused": {
                "value": 1,
                "unit": "check",
                "scope": "project",
                "scan": timestamp,
                "complete": True,
                "scoped": None,
            }
        }
    }
    issue = make_issue(
        "unused",
        "src/consumer/core.py",
        "unused-helper",
        tier=2,
        confidence="high",
        summary="unused helper",
    )
    state["work_items"] = {issue["id"]: issue}
    recompute_stats(state)
    actual_strict = state["strict_score"]
    assert actual_strict < 85.0
    path = state_file(root)
    save_state(state, path)

    tampered = read_json(path)
    for key in (
        "overall_score",
        "objective_score",
        "strict_score",
        "verified_strict_score",
    ):
        tampered[key] = 100.0
    code_quality = tampered["dimension_scores"]["Code quality"]
    code_quality["score"] = 100.0
    code_quality["strict"] = 100.0
    code_quality["verified_strict_score"] = 100.0
    path.write_text(json.dumps(tampered, indent=2) + "\n", encoding="utf-8")

    code, out, err = invoke_cli(
        monkeypatch, capsys, root, ["status", "--json"]
    )
    assert code == 0, out + err
    status_payload = loads_single_json(out)
    assert status_payload["strict_score"] == actual_strict
    assert status_payload["strict_target"]["met"] is False
    assert status_payload["certification"]["certified"] is False
    assert "target_not_met" in _blocker_codes(
        status_payload["strict_target"]["blockers"]
    )

    code, out, err = invoke_cli(
        monkeypatch, capsys, root, ["check", "--json"]
    )
    assert code == 3, out + err
    check_payload = loads_single_json(out)
    assert check_payload["ok"] is False
    assert check_payload["scores"]["strict"] == actual_strict
    assert "target_not_met" in _blocker_codes(check_payload["blockers"])

    code, out, err = invoke_cli(
        monkeypatch, capsys, root, ["next", "--format", "json"]
    )
    assert code == 0, out + err
    next_payload = loads_single_json(out)
    assert next_payload["strict_score"] == actual_strict
    strict_target = next_payload.get("strict_target")
    if not isinstance(strict_target, dict):
        strict_target = next_payload["narrative"]["strict_target"]
    assert strict_target["met"] is False
    assert strict_target["state"] == "below"


def test_certified_check_requires_drained_queue_and_mechanical_only_does_not(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = make_consumer_project(tmp_path, name="undrained-queue")
    _scan_clean(tmp_path, root)
    monkeypatch.chdir(root)
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))

    state_path = state_file(root)
    state = read_json(state_path)
    issue = make_issue(
        "review",
        "src/consumer/core.py",
        "open-review-item",
        tier=3,
        confidence="high",
        summary="open review item",
    )
    state["work_items"] = {issue["id"]: issue}
    save_state(state, state_path)
    state_dir = root / ".amussis"
    before = _state_dir_snapshot(state_dir)

    code, out, err = invoke_cli(monkeypatch, capsys, root, ["check", "--json"])
    assert code == 3, out + err
    payload = loads_single_json(out)
    assert payload["policy"] == "certified"
    assert "queue_not_drained" in _blocker_codes(payload["blockers"])
    blocker = next(
        item
        for item in payload["blockers"]
        if item["code"] == "queue_not_drained"
    )
    assert blocker["details"]["count"] == 1
    assert blocker["details"]["sample_ids"] == [issue["id"]]
    assert _state_dir_snapshot(state_dir) == before

    code, out, err = invoke_cli(
        monkeypatch,
        capsys,
        root,
        ["check", "--policy", "mechanical-only", "--json"],
    )
    assert code == 0, out + err
    mechanical = loads_single_json(out)
    assert mechanical["ok"] is True
    assert mechanical["strict_target"]["met"] is True
    assert "queue_not_drained" not in _blocker_codes(mechanical["blockers"])
    assert _state_dir_snapshot(state_dir) == before

    code, out, err = invoke_cli(monkeypatch, capsys, root, ["status", "--json"])
    assert code == 0, out + err
    status_payload = loads_single_json(out)
    assert "queue_not_drained" in _blocker_codes(
        status_payload["certification"]["blockers"]
    )
    assert "queue_not_drained" in _blocker_codes(
        status_payload["strict_target"]["blockers"]
    )

    fixed = read_json(state_path)
    fixed["work_items"][issue["id"]]["status"] = "fixed"
    save_state(fixed, state_path)
    code, out, err = invoke_cli(monkeypatch, capsys, root, ["check", "--json"])
    assert code == 3, out + err
    fixed_payload = loads_single_json(out)
    assert "queue_not_drained" not in _blocker_codes(fixed_payload["blockers"])
