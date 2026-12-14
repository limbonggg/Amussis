"""Acceptance contract on the real scan -> review-import loop.

Reproduces the measured loss: a fresh scan queues and clusters twenty
unscored subjective reviews; importing one holistic batch covers one dimension
and adds two findings. Before the fix the import pruned the nineteen
still-needed reviews from ``queue_order`` while the surfaces served the
``subjective_review::`` assessment requests instead, so every served ID was
absent from the queue and nineteen queued/indexed items were tracked nowhere.

This test drives real ``python -m amussis`` subprocesses (``scan``,
``review --prepare``, ``review --import``) against a throwaway project, then
compares all four surfaces (``status``, ``next``, ``next --format json``,
``plan queue``) and the engine snapshot. Served IDs, with cluster members
expanded, must mirror ``queue_order`` for queue-owned work — no silent
work loss. Unqueued *judgment* findings (``orphaned``, ``test_coverage``)
are an exception to that mirror rule: executable-by-default, they serve
without ever entering ``queue_order``.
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
from amussis.engine._plan.schema import is_judgment_detector
from amussis.engine._work_queue.snapshot import build_queue_snapshot
from amussis.engine.contracts.state_reads import (
    scan_profile_of,
    subjective_synthesis_suppressed,
)

REPO_ROOT = Path(__file__).resolve().parents[3]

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

    dimension = _batch_dimension(root)
    (root / "issues.json").write_text(
        json.dumps(_payload(dimension)), encoding="utf-8"
    )
    _checked(root, tmp_path, "review", "--import", "issues.json")

    plan = json.loads(
        (root / ".amussis" / "plan.json").read_text(encoding="utf-8")
    )
    state = json.loads(
        (root / ".amussis" / "state.json").read_text(encoding="utf-8")
    )
    queue_order = list(plan["queue_order"])

    covered_id = f"subjective::{dimension}"
    assert covered_id not in queue_order
    review_ids = {
        item_id
        for item_id, item in state["work_items"].items()
        if item.get("status") == "open" and item.get("detector") == "review"
    }
    assert len(review_ids) == 2
    assert not any(i.startswith("subjective::") for i in queue_order)
    placeholder_dims = {
        str(entry["detectors"]["subjective_assessment"]["dimension_key"])
        for entry in state["dimension_scores"].values()
        if isinstance(entry, dict)
        and isinstance(entry.get("detectors"), dict)
        and isinstance(entry["detectors"].get("subjective_assessment"), dict)
        and entry["detectors"]["subjective_assessment"].get("placeholder") is True
    }

    # Pin the default: an unflagged scan records the objective profile,
    # which suppresses subjective synthesis. The initial-review lane
    # does not block real mechanical work, so the phase is ``execute``
    # and still-placeholder dimensions serve nothing — even though
    # their placeholder score entries remain in state. (The explicit
    # ``--profile full`` lifecycle is exercised by the variant test at
    # the end of this file.)
    assert scan_profile_of(state) == "objective"
    assert subjective_synthesis_suppressed(state)
    assert placeholder_dims
    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == "execute"
    # Workflow markers are plan-level actions, not servable work items.
    # Dimensions are not queue rows, and under the objective profile
    # their canonical requests are not presented at all.
    non_workflow_queue = {
        item_id for item_id in queue_order if not item_id.startswith("workflow::")
    }
    served_canonical: set[str] = set()
    execution_ids = {item["id"] for item in snapshot.execution_items}
    # Unqueued judgment findings are executable-by-default and
    # serve alongside queued rows (orphaned needs_judgment; test_coverage
    # is tier-4) — they are never auto-queued, so they cannot mirror
    # queue_order. Queue-owned (auto_queue) and review work still must.
    judgment_ids = {
        item_id
        for item_id, item in state["work_items"].items()
        if item.get("status") == "open"
        and is_judgment_detector(str(item.get("detector", "")))
    }
    assert execution_ids == (
        non_workflow_queue | served_canonical | judgment_ids
    )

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
        elif detector == "subjective_review":
            # Canonical requests never enter queue_order; they serve
            # from the review lane, not the backlog.
            assert not (ids & set(queue_order))
            assert ids <= served_canonical | {
                item["id"] for item in snapshot.execution_items
            }
        elif is_judgment_detector(detector):
            # Judgment findings serve executable-by-default:
            # execution surface, not backlog, and never auto-queued.
            assert ids <= execution_ids, (
                f"judgment detector {detector} has open findings not "
                f"served: {sorted(ids - execution_ids)}"
            )
            assert not (ids & set(queue_order)), (
                f"judgment detector {detector} findings must not be "
                f"auto-queued: {sorted(ids & set(queue_order))}"
            )
            assert not (ids & backlog_ids), (
                f"judgment detector {detector} findings are execution "
                f"work, not backlog: {sorted(ids & backlog_ids)}"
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
    # Same exception as the snapshot assertion above: unqueued
    # judgment findings serve in ``next`` without queueing.
    assert served == non_workflow_queue | served_canonical | judgment_ids
    assert not any(issue_id.startswith("subjective::") for issue_id in served)


def test_unused_refusal_degrades_loudly_and_keeps_other_families_served(
    tmp_path: Path,
) -> None:
    """When no unused linter can run, the gap is loud and no family is lost.

    Runs the real CLI with the unused-linter seam stubbed to the documented
    refusal (the minimal-venv condition, reproducible on any host): the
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
                "never checked (install ruff: pip install ruff, or pyflakes: "
                "pip install pyflakes; verify with `ruff check --select "
                "F401,F841 .` or `python -m pyflakes .`, then rerun the scan)"
            )

        unused.detect_unused_result = _unused_refused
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
        (root / ".amussis" / "state.json").read_text(encoding="utf-8")
    )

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
    execution_ids = {item["id"] for item in snapshot.execution_items}
    for detector, ids in sorted(open_ids_by_detector.items()):
        if detector in auto_queue_detectors:
            assert ids <= set(plan["queue_order"])
        elif detector == "subjective_review":
            # Canonical requests serve from the review lane.
            assert ids <= execution_ids | backlog_ids, (
                f"{detector} findings lost: {sorted(ids - execution_ids - backlog_ids)}"
            )
        elif is_judgment_detector(detector):
            # Judgment findings (orphaned, test_coverage) are
            # executable-by-default under the objective profile: they
            # serve in execution without ever entering queue_order.
            assert ids <= execution_ids, (
                f"judgment detector {detector} findings lost: {sorted(ids - execution_ids)}"
            )
            assert not (ids & set(plan["queue_order"])), (
                f"judgment detector {detector} findings must not be "
                f"auto-queued: {sorted(ids & set(plan['queue_order']))}"
            )
        else:
            assert ids <= backlog_ids, (
                f"{detector} findings lost: {sorted(ids - backlog_ids)}"
            )


def test_explicit_full_profile_keeps_review_initial_lifecycle(
    tmp_path: Path,
) -> None:
    """Explicit ``--profile full`` keeps the review lifecycle alive.

    Counterpart to the default-objective test above: with full
    synthesis on, the same one-batch import leaves the snapshot in
    ``review_initial`` and canonical assessment requests for the
    still-placeholder dimensions serve alongside queued work.
    """
    root = tmp_path / "project-full"
    for relative, content in _FIXTURE_SOURCES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    _checked(root, tmp_path, "scan", "--profile", "full")
    _checked(root, tmp_path, "review", "--prepare")

    dimension = _batch_dimension(root)
    (root / "issues.json").write_text(
        json.dumps(_payload(dimension)), encoding="utf-8"
    )
    _checked(root, tmp_path, "review", "--import", "issues.json")

    plan = json.loads(
        (root / ".amussis" / "plan.json").read_text(encoding="utf-8")
    )
    state = json.loads(
        (root / ".amussis" / "state.json").read_text(encoding="utf-8")
    )
    assert scan_profile_of(state) == "full"
    assert not subjective_synthesis_suppressed(state)

    placeholder_dims = {
        str(entry["detectors"]["subjective_assessment"]["dimension_key"])
        for entry in state["dimension_scores"].values()
        if isinstance(entry, dict)
        and isinstance(entry.get("detectors"), dict)
        and isinstance(entry["detectors"].get("subjective_assessment"), dict)
        and entry["detectors"]["subjective_assessment"].get("placeholder") is True
    }
    assert placeholder_dims

    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == "review_initial"
    execution_ids = {item["id"] for item in snapshot.execution_items}
    canonical_ids = {
        f"subjective_review::.::{dim}" for dim in placeholder_dims
    }
    assert canonical_ids <= execution_ids
    non_workflow_queue = {
        item_id
        for item_id in plan["queue_order"]
        if not item_id.startswith("workflow::")
    }
    judgment_ids = {
        item_id
        for item_id, item in state["work_items"].items()
        if item.get("status") == "open"
        and is_judgment_detector(str(item.get("detector", "")))
    }
    assert execution_ids == non_workflow_queue | canonical_ids | judgment_ids
