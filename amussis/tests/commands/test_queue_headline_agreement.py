"""One queue, one headline: ``status``, ``plan queue`` and ``next`` must agree.

The defect these tests pin: twenty-five issues grouped into five plan clusters
produced, from three commands describing the same queue,

    status       Queue: 1 item
                 Focus: `c0` - 5/5 items remaining
                 Queue: 25 items (25 planned)
    next         Queue: 5 items (25 planned)   (payload total 5)
    plan queue   Queue: 5 items

Each site computed the sentence itself. The total counted collapsed cluster
entries, ``planned`` counted raw ``queue_order`` ids (so planned exceeded
total), and the active-cluster focus that ``next`` applies to its payload was
ignored by the headline. The invariant is one population in one unit:
``planned <= total``, and every surface that prints the headline prints the
same numbers.

Every test drives ``python -m amussis`` as a real subprocess against a
throwaway fixture project, so the sentence, the JSON payload and the plan block
are compared exactly as a caller sees them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.engine._plan.sync.review_import import sync_plan_after_review_import
from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[3]

#: ``Queue: 5 items``, ``Queue: 5 items (5 planned)``, ``Queue: 1 of 5 items``.
_QUEUE_LINE = re.compile(
    r"^\s*Queue: (?P<shown>\d+)(?: of (?P<available>\d+))? "
    r"(?:item|items)(?: \((?P<detail>[^)]*)\))?$"
)


def _project(
    tmp_path: Path,
    *,
    issues: int = 25,
    clusters: int = 5,
    cluster_size: int | None = None,
    active: str | None = None,
) -> Path:
    """A scanned fixture project whose plan groups its issues into clusters."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    for i in range(issues):
        (root / "src" / f"m{i}.py").write_text(
            f"def f{i}():\n    return {i}\n", encoding="utf-8"
        )

    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    items = {
        f"unused::src/m{i}.py::X": {
            "id": f"unused::src/m{i}.py::X",
            "status": "open",
            "detector": "unused",
            "file": f"src/m{i}.py",
            "summary": "unused symbol",
        }
        for i in range(issues)
    }
    state["work_items"] = dict(items)
    state["issues"] = dict(items)
    (state_dir / "state-python.json").write_text(json.dumps(state), encoding="utf-8")

    ids = sorted(items)
    per = (
        cluster_size
        if cluster_size is not None
        else max(1, issues // clusters) if clusters else 0
    )
    plan: dict = {
        "version": 8,
        "queue_order": ids,
        "skipped": {},
        "clusters": {
            f"c{k}": {"issue_ids": ids[k * per : (k + 1) * per]}
            for k in range(clusters)
        },
    }
    if active:
        plan["active_cluster"] = active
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


def _queue_lines(output: str) -> list[re.Match[str]]:
    return [m for line in output.splitlines() if (m := _QUEUE_LINE.match(line))]


def _headline(output: str) -> str:
    """The single ``Queue:`` line a surface prints as its headline."""
    matches = _queue_lines(output)
    assert len(matches) == 1, f"expected one queue headline, got {matches}: {output}"
    return matches[0].group(0).strip()


_SHAPES = [
    pytest.param({"clusters": 5}, id="five-clusters"),
    pytest.param({"clusters": 5, "active": "c0"}, id="five-clusters-focused"),
    pytest.param({"clusters": 1}, id="one-cluster-plus-loose"),
    pytest.param({"clusters": 0}, id="no-clusters"),
]


@pytest.mark.parametrize("shape", _SHAPES)
def test_headline_agrees_across_status_plan_queue_and_next(
    tmp_path: Path, shape: dict
) -> None:
    """One population in one unit: same sentence, and ``planned <= total``."""
    root = _project(tmp_path, **shape)

    status_out = _run_cli(root, tmp_path, "status").stdout
    plan_queue_out = _run_cli(root, tmp_path, "plan", "queue").stdout
    next_out = _run_cli(root, tmp_path, "next", "--count", "50").stdout
    payload = json.loads(
        _run_cli(root, tmp_path, "next", "--format", "json", "--count", "50").stdout
    )

    status_headline = _headline(status_out)
    assert status_headline == _headline(plan_queue_out)

    match = _QUEUE_LINE.match(status_headline)
    assert match is not None
    total = int(match.group("shown"))
    detail = match.group("detail") or ""
    planned = 0
    if "planned" in detail:
        planned = int(re.search(r"(\d+) planned", detail).group(1))
    assert planned <= total, f"planned must not exceed the queue: {status_headline}"

    assert payload["queue"]["total"] == total, (
        "the JSON payload and the headline must describe the same queue"
    )

    # ``next`` prints a pagination header and then the breakdown headline.
    next_lines = _queue_lines(next_out)
    assert next_lines, next_out
    assert next_lines[-1].group(0).strip() == status_headline


@pytest.mark.parametrize("shape", _SHAPES)
def test_next_pagination_header_never_exceeds_the_queue(
    tmp_path: Path, shape: dict
) -> None:
    """A truncated page says "N of M", never a second bare "Queue: N"."""
    root = _project(tmp_path, **shape)

    status_total = int(_QUEUE_LINE.match(_headline(_run_cli(root, tmp_path, "status").stdout)).group("shown"))
    next_out = _run_cli(root, tmp_path, "next", "--count", "1").stdout

    header = _queue_lines(next_out)[0]
    shown = int(header.group("shown"))
    available = header.group("available")
    assert shown <= status_total
    if shown < status_total:
        assert available is not None, (
            f"a truncated page must name the queue size: {header.group(0)}"
        )
        assert int(available) == status_total


def test_focused_cluster_headline_counts_members_not_the_whole_plan(
    tmp_path: Path,
) -> None:
    """Focusing ``c0`` describes its five items, and the plan size stays visible.

    ``status`` prints the queue headline and the living-plan block on one
    screen. The headline must describe what ``next`` renders (the cluster);
    the plan block keeps the plan's own size, without labelling it "Queue:".
    """
    root = _project(tmp_path, clusters=5, active="c0")

    status_out = _run_cli(root, tmp_path, "status").stdout
    assert _headline(status_out) == "Queue: 5 items (5 planned)"

    plan_out = _run_cli(root, tmp_path, "plan").stdout
    assert "## User-Ordered Queue (25 items)" in plan_out

    living = [line for line in status_out.splitlines() if "Living plan active:" in line]
    assert living == ["  Living plan active: 25 items ordered \u00b7 focus c0"], status_out
    assert "Living plan active: Queue:" not in status_out


def test_skipped_items_stay_out_of_the_planned_count(tmp_path: Path) -> None:
    """A skip removes the item from the queue; it is reported, not counted."""
    root = _project(tmp_path, issues=6, clusters=0)
    ids = sorted(
        json.loads((root / ".amussis" / "plan.json").read_text())["queue_order"]
    )
    attest = (
        "I have reviewed this triage skip against the code and I am not gaming "
        "the score by suppressing a real defect."
    )
    note = "not gaming: reviewed the detector output against the source."
    skip = _run_cli(
        root,
        tmp_path,
        "plan",
        "skip",
        ids[0],
        "--permanent",
        "--reason",
        "test",
        "--attest",
        attest,
        "--note",
        note,
    )
    assert skip.returncode == 0, skip.stdout + skip.stderr

    status_headline = _headline(_run_cli(root, tmp_path, "status").stdout)
    match = _QUEUE_LINE.match(status_headline)
    total = int(match.group("shown"))
    detail = match.group("detail") or ""
    assert total == 5
    assert "1 skipped" in detail
    assert "5 planned" in detail


def _import_project(tmp_path: Path) -> tuple[Path, set[str]]:
    """A mid-cycle project whose queue holds objective work and review findings."""
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_path"] = "."
    items: dict[str, dict] = {}
    for i in range(3):
        issue_id = f"unused::src/m{i}.py::X"
        items[issue_id] = {
            "id": issue_id,
            "status": "open",
            "detector": "unused",
            "file": f"src/m{i}.py",
            "summary": f"unused symbol {i}",
            "tier": 3,
            "confidence": "high",
        }
    review_id = "review::src/r0.py::holistic"
    items[review_id] = {
        "id": review_id,
        "status": "open",
        "detector": "review",
        "file": "src/r0.py",
        "summary": "existing review finding",
        "tier": 1,
        "confidence": "high",
        "detail": {"dimension": "naming_quality", "file": "src/r0.py", "line": 2},
    }
    state["work_items"] = dict(items)
    state["issues"] = dict(items)
    (state_dir / "state-python.json").write_text(json.dumps(state), encoding="utf-8")
    plan = {
        "version": 8,
        "queue_order": sorted(items),
        "skipped": {},
        "clusters": {},
        "plan_start_scores": {"strict": 50.0},
        "refresh_state": {"lifecycle_phase": "execute"},
    }
    (state_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return root, set(items)


def _apply_review_import(root: Path, issue_id: str) -> None:
    """Persist one imported review finding through the engine's import sync."""
    state_path = root / ".amussis" / "state-python.json"
    plan_path = root / ".amussis" / "plan.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    state["issues"][issue_id] = {
        "id": issue_id,
        "status": "open",
        "detector": "review",
        "file": "src/new.py",
        "summary": "imported review finding",
        "tier": 1,
        "confidence": "high",
        "detail": {"dimension": "naming_quality", "file": "src/new.py", "line": 9},
    }
    state["work_items"] = state["issues"]
    result = sync_plan_after_review_import(plan, state, inject_triage=False)
    assert result is not None
    assert result.stale_pruned_from_queue == []
    state_path.write_text(json.dumps(state), encoding="utf-8")
    plan_path.write_text(json.dumps(plan), encoding="utf-8")


def _queue_total(output: str) -> int:
    matches = _queue_lines(output)
    assert matches, f"surface printed no queue headline:\n{output}"
    return int(matches[-1].group("shown"))


def test_review_import_leaves_status_next_and_plan_queue_on_one_queue(
    tmp_path: Path,
) -> None:
    """After an import the three surfaces describe one queue and lose nothing.

    Frozen Wave-B acceptance: every served ID is queued and every queued ID is
    served. The import may add review findings; it may not shrink the queue of
    open objective work, and the ``status``/``next``/``plan queue`` counts must
    all describe the same population.
    """
    root, queued_before = _import_project(tmp_path)
    imported_id = "review::src/new.py::holistic"
    _apply_review_import(root, imported_id)

    status_total = _queue_total(_run_cli(root, tmp_path, "status").stdout)
    plan_total = _queue_total(_run_cli(root, tmp_path, "plan", "queue").stdout)
    next_out = _run_cli(root, tmp_path, "next", "--count", "50").stdout
    payload = json.loads(
        _run_cli(root, tmp_path, "next", "--format", "json", "--count", "50").stdout
    )

    assert status_total == plan_total == _queue_total(next_out)
    assert payload["queue"]["total"] == status_total

    plan = json.loads((root / ".amussis" / "plan.json").read_text(encoding="utf-8"))
    served = {
        item["id"] for item in payload["items"] if item.get("kind") == "issue"
    }
    assert served == set(plan["queue_order"])
    assert served == queued_before | {imported_id}
