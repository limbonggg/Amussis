"""``status`` must describe the queue ``next`` describes, and must not lie.

Two measured defects these tests pin, both on the same screen:

**The queue was built from a different plan.** ``status`` passed
``_active_plan(plan)`` -- ``None`` whenever ``queue_order`` and ``clusters``
were both empty -- to ``queue_context``, while ``next`` passed the loaded plan.
Nulling the plan changed the lifecycle phase, the queue size and the objective
backlog for identical files. Reachable by a pure user flow: resolve every item
in the queue, then run both commands.

    $ amussis plan resolve <each id> --note … --confirm
    $ amussis status      Queue: 2 items (2 subjective)
    $ amussis next        Queue: 1 item (1 planning step)

**The completion banner was inferred from the phase name.** On a first run --
11 open objective issues, 2 unassessed subjective dimensions, phase
``review_initial`` -- ``status`` printed

    Queue: 2 items (2 planned · 2 subjective)
    Objective queue complete (plan-start was 75.0). 2 subjective items remain.
    open (in-scope): 11 · open (out-of-scope carried): 0 · open (global): 11

Nothing had drained: the initial review precedes objective execution. The
banner now requires an empty objective backlog.

Every test drives ``python -m amussis`` as a subprocess against a throwaway
project, so the two commands are compared exactly as a user sees them.
"""

from __future__ import annotations

import json
import os
import re
from amussis.engine.plan_state import load_plan
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[3]

_QUEUE_LINE = re.compile(r"^\s*Queue: .*$", re.MULTILINE)
_IN_SCOPE = re.compile(r"open \(in-scope\): (\d+)")

_PLAN_SHAPES = {
    "no-plan-file": None,
    "empty-plan": {},
    "empty-queue-order": {"version": 8, "queue_order": [], "skipped": {}},
    "empty-queue-order-with-cycle": {
        "version": 8,
        "queue_order": [],
        "skipped": {},
        "plan_start_scores": {"strict": 75.0},
    },
    "review-order-with-cycle": {
        "version": 8,
        "queue_order": ["subjective::design_coherence", "subjective::error_handling"],
        "skipped": {},
        "plan_start_scores": {"strict": 75.0},
    },
    "ghost-focus-with-cycle": {
        "version": 8,
        "queue_order": [],
        "skipped": {},
        "plan_start_scores": {"strict": 75.0},
        "active_cluster": "c0",
    },
}


def _project(
    tmp_path: Path,
    *,
    plan: dict | None,
    issue_status: str = "open",
    issues: int = 11,
    subjective: bool = True,
    detector: str = "unused",
    confidence: str | None = None,
) -> Path:
    """A fixture project with ``issues`` objective work items and a plan."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    for i in range(issues):
        (root / "src" / f"m{i}.py").write_text("x = 1\n", encoding="utf-8")

    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00Z"
    state["scan_path"] = "."
    state["work_items"] = {}
    for i in range(issues):
        issue_id = f"{detector}::src/m{i}.py::X"
        issue = {
            "id": issue_id,
            "status": issue_status,
            "detector": detector,
            "file": f"src/m{i}.py",
            "summary": "finding",
        }
        if confidence is not None:
            issue["confidence"] = confidence
        state["work_items"][issue_id] = issue
    if subjective:
        state["dimension_scores"] = {
            name: {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "tier": 4,
                "detectors": {"subjective_assessment": {"placeholder": True}},
            }
            for name in ("design_coherence", "error_handling")
        }
    state.pop("plan", None)  # the sibling plan.json stays authoritative
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    if plan is not None:
        (state_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return root


def _run_cli(root: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    for key in ("AMUSSIS_ROOT", "AMUSSIS_OPERATOR_CONFIG", "AMUSSIS_TRUST_PLUGINS"):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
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
        check=False,
    )


def _headlines(output: str) -> list[str]:
    return [line.strip() for line in _QUEUE_LINE.findall(output)]


def _status_headline(output: str) -> str:
    lines = _headlines(output)
    assert len(lines) == 1, f"status must print one queue headline: {lines}\n{output}"
    return lines[0]


def _next_headline(output: str) -> str:
    lines = _headlines(output)
    assert lines, f"next printed no queue line:\n{output}"
    return lines[-1]


def _in_scope(output: str) -> int:
    match = _IN_SCOPE.search(output)
    assert match is not None, f"status printed no in-scope count:\n{output}"
    return int(match.group(1))


@pytest.mark.parametrize("shape", sorted(_PLAN_SHAPES))
@pytest.mark.parametrize("issue_status", ["open", "fixed"])
def test_status_and_next_describe_one_queue(
    tmp_path: Path, shape: str, issue_status: str
) -> None:
    """Same files, same plan, same sentence -- whatever the plan shape."""
    root = _project(tmp_path, plan=_PLAN_SHAPES[shape], issue_status=issue_status)

    status_out = _run_cli(root, tmp_path, "status").stdout
    next_out = _run_cli(root, tmp_path, "next", "--count", "50").stdout

    assert _status_headline(status_out) == _next_headline(next_out), (
        f"status and next describe different queues for plan shape {shape!r} "
        f"with {issue_status} issues"
    )


@pytest.mark.parametrize(
    ("detector", "confidence"),
    [("unused", None), ("smells", "low")],
    ids=["mechanical", "low-confidence"],
)
@pytest.mark.parametrize("shape", sorted(_PLAN_SHAPES))
@pytest.mark.parametrize("issue_status", ["open", "fixed"])
def test_status_never_announces_completion_while_work_is_open(
    tmp_path: Path,
    shape: str,
    issue_status: str,
    detector: str,
    confidence: str | None,
) -> None:
    """A completion banner above "open (in-scope): 11" is a contradiction.

    The ``low-confidence`` row is the one that caught the first fix: the banner
    gate read ``snapshot.objective_in_scope_count``, which drops
    low-confidence findings (what a test-zone scan produces), so eleven open
    findings read as a drained objective queue.

    Scope note: this matrix has no skipped issues and no review items, so the
    in-scope count is exactly the objective backlog.  With skips the two
    legitimately differ -- a skip is attested-out work and leaves the objective
    queue.
    """
    root = _project(
        tmp_path,
        plan=_PLAN_SHAPES[shape],
        issue_status=issue_status,
        detector=detector,
        confidence=confidence,
    )

    status_out = _run_cli(root, tmp_path, "status").stdout
    in_scope = _in_scope(status_out)

    if "Objective queue complete" in status_out:
        assert in_scope == 0, (
            "status claimed the objective queue was complete while reporting "
            f"{in_scope} open in-scope issues (plan shape {shape!r}):\n{status_out}"
        )


def test_no_focus_line_for_a_cluster_the_plan_does_not_carry(
    tmp_path: Path,
) -> None:
    """A persisted ``active_cluster`` can name a cluster that no longer exists.

    Both surfaces used to print ``Focus: `c0` — 0/0 items remaining`` for it.
    """
    root = _project(tmp_path, plan=_PLAN_SHAPES["ghost-focus-with-cycle"])

    for argv in (("status",), ("next", "--count", "50")):
        out = _run_cli(root, tmp_path, *argv).stdout
        assert "0/0 items remaining" not in out, out
        assert "Focus: `c0`" not in out, out


def test_completion_banner_survives_a_real_phase_transition(tmp_path: Path) -> None:
    """With the objective backlog drained, the transition banner still prints.

    Suppressing the banner everywhere would be the easy fix; this pins that the
    truthful case -- postflight workflow work left, nothing objective open --
    still announces the transition.
    """
    root = _project(
        tmp_path,
        plan={
            "version": 8,
            "queue_order": ["workflow::score-checkpoint"],
            "skipped": {},
            "plan_start_scores": {"strict": 75.0},
        },
        issue_status="fixed",
        subjective=False,
    )

    status_out = _run_cli(root, tmp_path, "status").stdout

    assert _in_scope(status_out) == 0, status_out
    assert "Objective queue complete (plan-start was 75.0)." in status_out, status_out
    assert "1 workflow item remains." in status_out, status_out


def test_resolving_the_whole_queue_keeps_status_and_next_in_step(
    tmp_path: Path,
) -> None:
    """The flow that exposed the nulled plan: resolve everything, then look.

    Resolving the last item empties ``queue_order`` and rebaselines
    ``plan_start_scores``. ``status`` used to drop the plan at that point and
    report the initial-review queue while ``next`` reported the scan phase.
    """
    ids = [f"unused::src/m{i}.py::X" for i in range(3)]
    root = _project(
        tmp_path,
        plan={
            "version": 8,
            "queue_order": ids,
            "skipped": {},
            "plan_start_scores": {"strict": 75.0},
        },
        issues=3,
    )

    note = "Removed the unused symbol and confirmed the module still imports."
    for issue_id in ids:
        resolved = _run_cli(
            root, tmp_path, "plan", "resolve", issue_id, "--note", note, "--confirm"
        )
        assert resolved.returncode == 0, resolved.stdout + resolved.stderr

    plan = load_plan(root / ".amussis" / "plan.json")
    assert plan["queue_order"] == []

    status_out = _run_cli(root, tmp_path, "status").stdout
    next_out = _run_cli(root, tmp_path, "next", "--count", "50").stdout

    assert _status_headline(status_out) == _next_headline(next_out), (
        f"after resolving the whole queue:\nstatus: {status_out}\nnext: {next_out}"
    )
