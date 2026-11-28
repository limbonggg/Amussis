"""Frozen Wave-B acceptance on the real scan -> review-import loop.

Reproduces the loss QA measured: a fresh scan queues and clusters twenty
unscored subjective reviews; importing one holistic batch covers one dimension
and adds two findings. Before the fix the import pruned the nineteen
still-needed reviews from ``queue_order`` while the surfaces served the
``subjective_review::`` assessment requests instead, so every served ID was
absent from the queue and nineteen queued/indexed items were tracked nowhere.

This test drives real ``python -m amussis`` subprocesses (``scan``,
``review --prepare``, ``review --run-batches --dry-run``, ``review
--import-run``) against a throwaway project, then compares all four surfaces
(``status``, ``next``, ``next --format json``, ``plan queue``) and the engine
snapshot. Served IDs, with cluster members expanded, must equal
``queue_order`` exactly — no silent work loss, no unqueued work served.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

from amussis.base.registry import DETECTORS
from amussis.engine._work_queue.snapshot import build_queue_snapshot

REPO_ROOT = Path(__file__).resolve().parents[3]

#: ``Queue: 3 items``, ``Queue: 1 of 3 items``, then any trailing detail.
_QUEUE_LINE = re.compile(
    r"^\s*Queue: (?P<shown>\d+)(?: of (?P<available>\d+))? (?:item|items)\b"
)

_FIXTURE_SOURCES = {
    "src/a.py": (
        "import os\n"
        "import sys\n"
        "\n"
        "\n"
        "def one():\n"
        "    return 1\n"
        "\n"
        "\n"
        "def one():\n"
        "    return 2\n"
        "\n"
        "\n"
        "def unused_local():\n"
        "    q = 3\n"
        "    return 4\n"
    ),
    "src/b.py": (
        "import json\n"
        "\n"
        "\n"
        "def two(items):\n"
        "    out = []\n"
        "    for item in items:\n"
        "        out.append(item)\n"
        "    return out\n"
    ),
    "src/c.py": "def three():\n    return 3\n",
}


def _run_cli(root: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    for key in ("AMUSSIS_ROOT", "AMUSSIS_OPERATOR_CONFIG", "AMUSSIS_TRUST_PLUGINS"):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    env["AMUSSIS_NO_BADGE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=root,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=180,
    )


def _checked(root: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    result = _run_cli(root, tmp_path, *args)
    assert result.returncode == 0, (
        f"`amussis {' '.join(args)}` failed\nstdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    return result


def _queue_total(output: str) -> int:
    matches = [m for line in output.splitlines() if (m := _QUEUE_LINE.match(line))]
    assert matches, f"surface printed no queue headline:\n{output}"
    return int(matches[-1].group("shown"))


def _batch_dimension(root: Path) -> str:
    packets = sorted(
        (root / ".amussis" / "review_packets").glob("review_packet_blind_*.json")
    )
    assert packets, "review --prepare wrote no blind packet"
    packet = json.loads(packets[-1].read_text(encoding="utf-8"))
    return packet["investigation_batches"][0]["dimensions"][0]


def _run_dir(root: Path) -> Path:
    runs = [
        run
        for run in (root / ".amussis" / "subagents" / "runs").iterdir()
        if (run / "prompts" / "batch-1.md").exists()
    ]
    assert len(runs) == 1, f"expected one dry-run batch, found {runs}"
    return runs[0]


def _payload(dimension: str) -> dict:
    return {
        "assessments": {dimension: 82},
        "dimension_notes": {
            dimension: {
                "evidence": ["module seams cross orchestration"],
                "impact_scope": "subsystem",
                "fix_scope": "multi_file_refactor",
                "confidence": "high",
                "issues_preventing_higher_score": "Cross-cutting regression risk remains.",
            }
        },
        "dimension_judgment": {
            dimension: {
                "strengths": ["consistent module boundaries"],
                "dimension_character": "structural coupling between subsystems",
                "score_rationale": (
                    "Orchestration seams cross module boundaries creating "
                    "coupling that impacts maintainability."
                ),
            }
        },
        "issues": [
            {
                "dimension": dimension,
                "identifier": "cycle",
                "summary": "Import cycle between a and b",
                "related_files": ["src/b.py", "src/c.py"],
                "evidence": ["cyclic import"],
                "suggestion": "invert dependency",
                "confidence": "high",
                "impact_scope": "subsystem",
                "fix_scope": "multi_file_refactor",
            },
            {
                "dimension": dimension,
                "identifier": "facade_bypass",
                "summary": "Facade bypass in src/a.py",
                "related_files": ["src/a.py", "src/b.py"],
                "evidence": ["direct import crosses module boundary"],
                "suggestion": "route through the facade",
                "confidence": "high",
                "impact_scope": "subsystem",
                "fix_scope": "multi_file_refactor",
            },
        ],
    }


def test_scan_cluster_one_batch_import_keeps_served_equal_to_queue(
    tmp_path: Path,
) -> None:
    """Served IDs == ``queue_order`` after the real one-batch review import."""
    root = tmp_path / "project"
    for relative, content in _FIXTURE_SOURCES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    _checked(root, tmp_path, "scan")
    _checked(root, tmp_path, "review", "--prepare")
    _checked(root, tmp_path, "review", "--run-batches", "--dry-run", "--only-batches", "1")

    dimension = _batch_dimension(root)
    run_dir = _run_dir(root)
    (run_dir / "results").mkdir(exist_ok=True)
    (run_dir / "results" / "batch-1.raw.txt").write_text(
        json.dumps(_payload(dimension)), encoding="utf-8"
    )
    _checked(
        root,
        tmp_path,
        "review",
        "--import-run",
        str(run_dir.relative_to(root)),
    )

    plan = json.loads(
        (root / ".amussis" / "plan.json").read_text(encoding="utf-8")
    )
    state = json.loads(
        (root / ".amussis" / "state-python.json").read_text(encoding="utf-8")
    )
    queue_order = list(plan["queue_order"])

    # The import covers one dimension (its review findings represent it) and
    # appends those findings; the other nineteen reviews keep their slots.
    covered_id = f"subjective::{dimension}"
    assert covered_id not in queue_order
    review_ids = {
        item_id
        for item_id, item in state["work_items"].items()
        if item.get("status") == "open" and item.get("detector") == "review"
    }
    assert len(review_ids) == 2
    subjective_ids = {i for i in queue_order if i.startswith("subjective::")}
    assert len(subjective_ids) == 19
    placeholder_dims = {
        str(entry["detectors"]["subjective_assessment"]["dimension_key"])
        for entry in state["dimension_scores"].values()
        if isinstance(entry, dict)
        and isinstance(entry.get("detectors"), dict)
        and isinstance(entry["detectors"].get("subjective_assessment"), dict)
        and entry["detectors"]["subjective_assessment"].get("placeholder") is True
    }
    assert {i.split("::", 1)[1] for i in subjective_ids} == placeholder_dims

    # Engine-level frozen acceptance: execution items are the live queue.
    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == "review_initial"
    assert {item["id"] for item in snapshot.execution_items} == set(queue_order)

    # Family rule for open work (env-independent, registry-derived):
    # * detectors with auto_queue=True (unused, logs) must have every open
    #   finding in queue_order — cluster sync appends active auto-cluster
    #   members at scan time;
    # * `review` findings are queued by the import itself (the imported
    #   findings are the executable work), so they must be in queue_order;
    # * every other detector is planned_only: triage owns its queueing, so
    #   its open findings must be OUT of queue_order but ON the backlog
    #   partition (rendered by `plan`), never on no surface at all.
    auto_queue_detectors = {
        name
        for name, meta in DETECTORS.items()
        if getattr(meta, "auto_queue", False)
    }
    open_ids_by_detector: dict[str, set[str]] = {}
    for item_id, item in state["work_items"].items():
        if item.get("status") == "open":
            open_ids_by_detector.setdefault(str(item.get("detector", "")), set()).add(
                item_id
            )
    backlog_ids = {item["id"] for item in snapshot.backlog_items}
    for detector, ids in sorted(open_ids_by_detector.items()):
        if detector in auto_queue_detectors or detector == "review":
            assert ids <= set(queue_order), (
                f"detector {detector} has open findings missing from "
                f"queue_order: {sorted(ids - set(queue_order))}"
            )
        else:
            assert not (ids & set(queue_order)), (
                f"planned_only detector {detector} findings must not be "
                f"auto-queued: {sorted(ids & set(queue_order))}"
            )
            assert ids <= backlog_ids, (
                f"planned_only detector {detector} has open findings on no "
                f"surface (not in backlog): {sorted(ids - backlog_ids)}"
            )

    status_out = _checked(root, tmp_path, "status").stdout
    plan_queue_out = _checked(root, tmp_path, "plan", "queue").stdout
    next_out = _checked(root, tmp_path, "next", "--count", "50").stdout
    payload = json.loads(
        _checked(
            root, tmp_path, "next", "--format", "json", "--count", "50"
        ).stdout
    )

    totals = {
        "status": _queue_total(status_out),
        "plan queue": _queue_total(plan_queue_out),
        "next": _queue_total(next_out),
        "next json": payload["queue"]["total"],
    }
    assert len(set(totals.values())) == 1, totals
    assert totals["next json"] == len(payload["items"])

    # A cluster meta item serializes its full member items, not bare IDs.
    served: set[str] = set()
    for item in payload["items"]:
        members = item.get("members") or []
        if members:
            served.update(
                str(member["id"]) if isinstance(member, dict) else str(member)
                for member in members
            )
        else:
            served.add(str(item["id"]))
    assert served == set(queue_order)
    assert not any(
        issue_id.startswith("subjective_review::") for issue_id in served
    )


def test_unused_refusal_degrades_loudly_and_keeps_other_families_served(
    tmp_path: Path,
) -> None:
    """When no unused linter can run, the gap is loud and no family is lost.

    Runs the real CLI with the unused-linter seam stubbed to the documented
    refusal (the QA minimal-venv condition, reproducible on any host): the
    persisted coverage record must disclose the gap, and every other open
    family must keep its surface (queue or backlog).
    """
    root = tmp_path / "project-nolint"
    for relative, content in _FIXTURE_SOURCES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    env = dict(os.environ)
    for key in ("AMUSSIS_ROOT", "AMUSSIS_OPERATOR_CONFIG", "AMUSSIS_TRUST_PLUGINS"):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    env["AMUSSIS_NO_BADGE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # The venv interpreter usually has ruff installed, so the refusal must be
    # forced at the seam the CLI itself uses (`detect_unused_checked`), the
    # same bridge pattern `tests/commands/scan/test_python_detector_refusal_cli.py`
    # pins: only the linter seam is stubbed; phases, coverage recording, the
    # merge and persistence are production code.
    bridge = textwrap.dedent(
        """
        import sys
        from pathlib import Path

        from amussis.cli import main as cli_main
        from amussis.languages.python.detectors import unused

        def _unused_refused(path, category="all"):
            # Keep the real discovered-file denominator: the refusal recorder
            # stays quiet for an empty tree (nothing went unmeasured), and a
            # non-empty fixture must surface the gap.
            total = len(list(Path(path).rglob("*.py")))
            return [], total, (
                "neither ruff nor pyflakes could run, so unused symbols were "
                "never checked (install ruff or pyflakes)"
            )

        unused.detect_unused_checked = _unused_refused
        sys.argv = ["amussis", "scan", "--path", "."]
        cli_main()
        """
    )
    result = subprocess.run(
        [sys.executable, "-B", "-c", bridge],
        cwd=root,
        env=env,
        text=True,
        capture_output=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Coverage reduced (unused)" in result.stdout

    plan = json.loads((root / ".amussis" / "plan.json").read_text(encoding="utf-8"))
    state = json.loads(
        (root / ".amussis" / "state-python.json").read_text(encoding="utf-8")
    )

    # The refusal is recorded on the persisted coverage surface with its
    # remediation, so the missing detector is disclosed, never silent.
    unused_records = [
        record
        for record in (state.get("scan_coverage") or {})
        .get("python", {})
        .get("detectors", {})
        .values()
        if isinstance(record, dict) and record.get("detector") == "unused"
    ]
    assert unused_records, "refused unused detector published no coverage record"
    assert all(
        record.get("status") == "reduced" and record.get("remediation")
        for record in unused_records
    )

    # No unused findings -> no unused ids anywhere -> auto_queue rule holds
    # vacuously; the judgment families must still be backlog-served.
    auto_queue_detectors = {
        name
        for name, meta in DETECTORS.items()
        if getattr(meta, "auto_queue", False)
    }
    assert not any(
        issue_id.startswith(("unused::", "logs::"))
        for issue_id in plan["queue_order"]
    )
    open_ids_by_detector: dict[str, set[str]] = {}
    for item_id, item in state["work_items"].items():
        if item.get("status") == "open":
            open_ids_by_detector.setdefault(str(item.get("detector", "")), set()).add(
                item_id
            )
    snapshot = build_queue_snapshot(state, plan=plan)
    backlog_ids = {item["id"] for item in snapshot.backlog_items}
    for detector, ids in sorted(open_ids_by_detector.items()):
        if detector in auto_queue_detectors:
            assert ids <= set(plan["queue_order"])
        else:
            assert ids <= backlog_ids, (
                f"{detector} findings lost: {sorted(ids - backlog_ids)}"
            )
