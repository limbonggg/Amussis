"""A review import must not fabricate a scan in the scan ledger.

Both import doors reuse ``merge_scan`` to upsert their findings. Before this
pin that merge advanced ``scan_count``, overwrote ``last_scan``, refreshed the
tool/hash/scan-path metadata, and appended a ``scan_history`` row — so status,
score trends, and scan-count-gated workflow all reported a scan that never
measured the tree. ``--scan-after-import`` could then defer (or fail) while the
ledger had already advanced.

The contract pinned here is narrow: an import may change findings, potentials,
assessments and computed scores (those are its job), but the scan ledger moves
only when ``merge_scan`` records a real scan.

Mutation-kill map:
- M1 import merge records scan metadata (the original bug) → the ledger
  snapshot comparison in ``test_import_does_not_advance_scan_ledger``.
- M2 import merge appends a ``scan_history`` row → history length comparison.
- M3 the over-correction that skips the whole merge tail, dropping assessment
  durability or the score recompute → the score/assessment assertions in the
  same test.
- M4 the opposite over-correction, a real scan no longer recording its ledger
  → ``test_real_scan_merge_appends_exactly_one_row``.
"""

from __future__ import annotations

from copy import deepcopy

import pytest

from amussis.intelligence.review import (
    import_holistic_issues,
    import_review_issues,
)
from amussis.state import MergeScanOptions, empty_state, merge_scan

LAST_SCAN = "2026-11-01T12:00:00+00:00"
LEDGER_KEYS = (
    "last_scan",
    "scan_count",
    "scan_history",
    "tool_hash",
    "tool_version",
    "scan_path",
    "scan_completeness",
)


def _seeded_state() -> dict:
    """A state whose ledger records one completed real scan."""
    state = empty_state()
    state["last_scan"] = LAST_SCAN
    state["scan_count"] = 4
    state["scan_history"] = [
        {"timestamp": LAST_SCAN, "lang": "typescript", "diff_new": 2}
    ]
    state["tool_hash"] = "deadbeef"
    state["tool_version"] = "0.1.1"
    state["scan_path"] = "src"
    state["scan_completeness"] = {"typescript": "full"}
    return state


def _payload() -> dict:
    return {
        "issues": [
            {
                "file": "src/example.ts",
                "dimension": "naming_quality",
                "identifier": "vague_name",
                "summary": "Name does not describe its behavior",
                "confidence": "high",
                "suggestion": "Rename it after the operation it performs",
                "related_files": ["src/example.ts"],
                "evidence": ["The helper is called handle()"],
            }
        ],
        "assessments": {"naming_quality": 82},
    }


def _ledger(state: dict) -> dict:
    return {key: deepcopy(state[key]) for key in LEDGER_KEYS}


@pytest.mark.parametrize(
    "import_fn", [import_holistic_issues, import_review_issues]
)
def test_import_does_not_advance_scan_ledger(import_fn, tmp_path) -> None:
    """Kills M1/M2: an import may merge findings, but not count as a scan."""
    state = _seeded_state()
    before = _ledger(state)

    diff = import_fn(_payload(), state, "typescript", project_root=tmp_path)

    assert diff["new"] == 1
    assert _ledger(state) == before
    # The import's actual job still happened: the assessment is durable and
    # the score recompute ran against the merged findings.
    assert state["subjective_assessments"]["naming_quality"]["score"] == 82.0
    assert state["dimension_scores"]["Naming quality"]["score"] == 82.0


@pytest.mark.parametrize(
    "import_fn", [import_holistic_issues, import_review_issues]
)
def test_first_import_does_not_create_a_scan(import_fn, tmp_path) -> None:
    """An import before the first scan must not fabricate one either."""
    state = empty_state()

    import_fn(_payload(), state, "typescript", project_root=tmp_path)

    assert state["last_scan"] is None
    assert state["scan_count"] == 0
    assert state.get("scan_history") == []
    assert state["scan_metadata"]["source"] == "empty"


def test_real_scan_merge_appends_exactly_one_row() -> None:
    """Kills M4: the ledger is for real scans, and each writes one row."""
    state = _seeded_state()
    previous_count = state["scan_count"]
    previous_history = len(state["scan_history"])

    merge_scan(
        state,
        [],
        MergeScanOptions(lang="typescript", scan_path="src"),
    )

    assert state["scan_count"] == previous_count + 1
    assert len(state["scan_history"]) == previous_history + 1
    entry = state["scan_history"][-1]
    assert entry["timestamp"] == state["last_scan"]
    assert entry["lang"] == "typescript"
