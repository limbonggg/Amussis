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
import subprocess
from pathlib import Path

from amussis.engine._state.schema import empty_state
from amussis.tests._cli_harness import run_cli, write_tree


def _fixture_project(tmp_path: Path) -> Path:
    return write_tree(
        tmp_path / "project",
        {"src/sample.py": "def answer():\n    return 42\n"},
    )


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


def _prepare(tmp_path: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    root = _scanned_project(tmp_path)
    result = run_cli(
        tmp_path,
        root,
        "review",
        "--prepare",
        "--path",
        ".",
        "--dimensions",
        "naming_quality",
        timeout=120,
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

    assert "query.json" not in result.stdout, (
        "the prepare summary a reviewer follows must not point at the full "
        f"query artifact either:\n{result.stdout}"
    )


def test_full_packet_workflow_still_points_at_the_blind_packet(tmp_path: Path) -> None:
    """The unblinded packet's workflow keeps directing the reviewer to the blind one."""
    _result, query, _blind = _packets(tmp_path)

    workflow = query["workflow"]
    assert isinstance(workflow, list)
    assert "blind packet" in workflow[0].lower()
    assert "do NOT read the full packet" in workflow[0], (
        "the full packet's workflow must name the artifact it forbids: "
        f"{workflow[0]!r}"
    )
