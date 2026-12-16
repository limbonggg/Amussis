"""Blind review packets must not point the reviewer at score anchors.

``review --prepare`` writes two packets: the full ``query.json`` (which
carries ``narrative`` with strict-score anchors) and the blind copy (which
strips them). The blind copy's own workflow used to send the reviewer to
``.amussis/query.json`` for context, excerpts, and investigation batches, so
following the product's first instruction re-exposed exactly the anchors the
blind copy exists to hide. These tests drive the real CLI door and inspect
the generated blind packet, not the constant that builds it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[4]


def _fixture_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    return root


def _scanned_project(tmp_path: Path) -> Path:
    """A fixture project with a completed scan recorded in its state file."""
    root = _fixture_project(tmp_path)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    (state_dir / "state-python.json").write_text(json.dumps(state), encoding="utf-8")
    return root


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _prepare(tmp_path: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    root = _scanned_project(tmp_path)
    result = subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [
            sys.executable,
            "-B",
            "-m",
            "amussis",
            "review",
            "--prepare",
            "--path",
            ".",
            "--dimensions",
            "naming_quality",
        ],
        cwd=root,
        env=_cli_env(root, tmp_path),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result, root


def _packets(tmp_path: Path) -> tuple[subprocess.CompletedProcess[str], dict, dict]:
    result, root = _prepare(tmp_path)
    query = json.loads(
        (root / ".amussis" / "query.json").read_text(encoding="utf-8")
    )
    blind_path = Path(query["blind_packet_path"])
    assert blind_path.exists(), "prepare must persist the blind packet it announces"
    blind = json.loads(blind_path.read_text(encoding="utf-8"))
    return result, query, blind


def test_blind_packet_workflow_never_points_at_query_json(tmp_path: Path) -> None:
    result, _query, blind = _packets(tmp_path)

    workflow = blind["workflow"]
    assert isinstance(workflow, list)
    assert workflow, "the blind packet must carry a workflow"
    for step in workflow:
        lowered = step.lower()
        assert "query.json" not in lowered, (
            "the blind packet's own workflow sends the reviewer to the full "
            f"query artifact that carries score anchors: {step!r}"
        )
        assert "narrative" not in lowered, (
            f"the blind packet's workflow names the anchor field: {step!r}"
        )
        assert "do not read" not in lowered, (
            f"the blind packet's workflow contradicts itself: {step!r}"
        )
        assert "don't read" not in lowered, (
            f"the blind packet's workflow contradicts itself: {step!r}"
        )

    assert "blind packet" in workflow[0].lower(), (
        "step 1 must point at the anchor-free packet it belongs to, not leave "
        f"the reviewer without its context: {workflow[0]!r}"
    )
    assert "holistic_context" in blind, (
        "the blind packet must carry the context step 1 promises"
    )
    assert "investigation_batches" in blind, (
        "the blind packet must carry the batches step 1 promises"
    )
    for key in ("narrative", "strict_target", "score_snapshot", "subjective_at_target"):
        assert key not in blind, f"blind packet leaked score anchor {key!r}"
    assert blind["retrospective"] is True
    assert blind["retrospective_max_issues"] == 30
    assert blind["retrospective_max_batch_items"] == 20
    assert "prepared_packet_contract" not in blind

    assert "query.json" not in result.stdout, (
        "the prepare summary a reviewer follows must not point at the full "
        f"query artifact either:\n{result.stdout}"
    )


_QUERY_FORBIDDEN_KEYS = {
    "narrative",
    "strict_target",
    "strict_target_progress",
    "score_snapshot",
    "subjective_at_target",
    "prepared_packet_contract",
    "dimension_contexts",
    "historical_review_issues",
    "historical_issue_focus",
    "scan_evidence",
    "existing_issues",
    "config_hash",
}


def _all_keys(node: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(node, dict):
        keys.update(str(key) for key in node)
        for value in node.values():
            keys |= _all_keys(value)
    elif isinstance(node, list):
        for item in node:
            keys |= _all_keys(item)
    return keys


def test_prepare_query_is_sanitized_blind_projection(tmp_path: Path) -> None:
    """query.json is the blind packet plus tiny operational metadata only."""
    _result, query, blind = _packets(tmp_path)
    metadata = {
        "blind_packet_path",
        "blind_packet_sha256",
        "blind_packet_hmac",
        "next_command",
        "session_baseline",
    }

    assert set(query) - metadata == set(blind)
    for key in blind:
        assert query[key] == blind[key]
    for required in ("blind_packet_path", "blind_packet_sha256", "next_command"):
        assert required in query
    assert query["next_command"].startswith("amussis review --import ")
    leaked = _all_keys(query) & _QUERY_FORBIDDEN_KEYS
    assert leaked == set(), f"prepare query leaked anchors: {sorted(leaked)}"
    assert "query.json" not in json.dumps(query["workflow"])
    assert "do not read" not in json.dumps(query["workflow"]).lower()
