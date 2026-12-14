"""A narrowed re-scan must not raise the headline by washing out carried debt.

Measured defect: after a full scan (strict 86.3), scanning a four-file
subdir repointed the persisted scope and the headline rose to 88.8 because
785+ out-of-scope findings left both the numerator and the denominators.
The headline scores the full known-open inventory -- in-scope refreshed plus
out-of-scope carried -- while a partial scan's denominators stay at the
widest known values until a full-scope scan re-measures them. These pins
reproduce the inflation pattern at unit scale: pre-fix the partial headline
was 100.0 against a full-scan 16.7.
"""

from __future__ import annotations

from amussis.engine._scoring.state_integration import recompute_stats
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.state_reads import scan_path_of


def _issue(issue_id: str, file: str) -> dict:
    return {
        "id": issue_id,
        "file": file,
        "detector": "smells",
        "status": "open",
        "confidence": "high",
        "tier": 3,
        "summary": "x",
        "zone": "production",
    }


def _full_inventory_state() -> dict:
    """Twenty failing files outside ``src/sub``; the subdir itself is clean."""
    state = empty_state()
    state["work_items"] = {
        f"out-{i}": _issue(f"out-{i}", f"src/out{i}.py") for i in range(20)
    }
    state["potentials"] = {"python": {"smells": 24}}
    state["scan_path"] = "."
    return state


def test_recompute_counts_carried_findings_in_the_headline() -> None:
    full = _full_inventory_state()
    recompute_stats(full, scan_path=".")
    assert full["strict_score"] == 16.7
    assert full["overall_score"] == 16.7

    partial = _full_inventory_state()
    recompute_stats(partial, scan_path="src/sub")
    assert partial["strict_score"] == full["strict_score"]
    assert partial["overall_score"] == full["overall_score"]
    assert partial["stats"]["total"] == 20


def test_partial_rescan_merge_preserves_headline_and_denominators() -> None:
    state = empty_state()
    findings = [_issue(f"out-{i}", f"src/out{i}.py") for i in range(20)]
    merge_scan(
        state,
        findings,
        MergeScanOptions(lang="python", scan_path=".", potentials={"smells": 24}),
    )
    assert state["strict_score"] == 16.7

    # Clean four-file subdir re-scan: no fresh findings, sub-scope checks.
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python", scan_path="src/sub", potentials={"smells": 4}
        ),
    )

    assert state["strict_score"] == 16.7
    assert state["overall_score"] == 16.7
    record = state["potentials"]["python"]["smells"]
    assert record["value"] == 24
    assert record["complete"] is True
    assert record["scoped"]["value"] == 4
    assert scan_path_of(state) == "src/sub"
    still_open = [
        issue for issue in state["work_items"].values() if issue["status"] == "open"
    ]
    assert len(still_open) == 20


def test_full_rescan_remeasures_denominators() -> None:
    state = empty_state()
    findings = [_issue(f"out-{i}", f"src/out{i}.py") for i in range(20)]
    merge_scan(
        state,
        findings,
        MergeScanOptions(lang="python", scan_path=".", potentials={"smells": 24}),
    )
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python", scan_path="src/sub", potentials={"smells": 4}
        ),
    )
    record = state["potentials"]["python"]["smells"]
    assert record["value"] == 24
    assert record["complete"] is True

    merge_scan(
        state,
        [],
        MergeScanOptions(lang="python", scan_path=".", potentials={"smells": 10}),
    )
    record = state["potentials"]["python"]["smells"]
    assert record["value"] == 10
    assert record["complete"] is True
