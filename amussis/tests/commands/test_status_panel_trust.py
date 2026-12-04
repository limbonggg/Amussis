"""Status panel trust: real structural areas and degradable metrics.

The structural-debt panel grouped every T3/T4 item by file and printed the
result, so synthetic ``subjective_review`` assessment requests (file ``.``)
became an ``(unknown)`` area with a workflow command no operator can run.  The
metrics line likewise trusted every nested ``codebase_metrics`` value and
crashed the whole dashboard on one non-numeric field.
"""

from __future__ import annotations

import pytest

from amussis.app.commands.status.render import show_structural_areas
from amussis.app.commands.status.summary import print_scan_metrics


def _structural_issue(
    issue_id: str,
    *,
    file: str,
    tier: int,
    status: str = "open",
    detector: str = "structural",
) -> dict:
    return {
        "id": issue_id,
        "file": file,
        "tier": tier,
        "status": status,
        "detector": detector,
        "confidence": "medium",
        "summary": issue_id,
    }


def _assessment_request(issue_id: str) -> dict:
    return {
        "id": issue_id,
        "file": ".",
        "tier": 4,
        "status": "open",
        "detector": "subjective_review",
        "confidence": "low",
        "summary": "no holistic review on record",
        "detail": {"reason": "unassessed", "dimension": issue_id.rsplit("::", 1)[-1]},
    }


def _scanned_state(metrics: object) -> dict:
    return {
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_count": 3,
        "codebase_metrics": metrics,
    }


def test_structural_panel_does_not_treat_assessment_requests_as_an_unknown_area(
    capsys,
) -> None:
    """Synthetic review requests are not file areas and must not own a row."""
    issues: dict[str, dict] = {}
    for index in range(3):
        issues[f"a{index}"] = _structural_issue(
            f"a{index}", file=f"src/alpha/a{index}.py", tier=3
        )
    for index in range(3):
        issues[f"b{index}"] = _structural_issue(
            f"b{index}", file=f"src/beta/b{index}.py", tier=4
        )
    for index in range(20):
        issue_id = f"subjective_review::.::dimension_{index}"
        issues[issue_id] = _assessment_request(issue_id)

    show_structural_areas({"issues": issues})

    out = capsys.readouterr().out
    assert "Structural Debt" in out
    assert "src/alpha" in out
    assert "src/beta" in out
    assert "(unknown)" not in out
    assert "amussis show (unknown)" not in out
    assert "amussis show <area> --status all --top 50" in out
    assert "--status wontfix" not in out


def test_structural_panel_is_silent_when_only_assessment_requests_exist(capsys) -> None:
    """Twenty review requests are review work, not structural debt by area."""
    issues = {
        f"subjective_review::.::dimension_{index}": _assessment_request(
            f"subjective_review::.::dimension_{index}"
        )
        for index in range(20)
    }

    show_structural_areas({"issues": issues})

    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "metrics",
    [
        {"python": {"total_files": "many", "total_loc": 10, "total_directories": 2}},
        {"python": {"total_files": 3, "total_loc": None, "total_directories": 2}},
        {"python": {"total_files": 3, "total_loc": 10, "total_directories": True}},
        {"python": {"total_files": 3, "total_loc": 10, "total_directories": 2}, "rust": ["junk"]},
    ],
)
def test_non_numeric_codebase_metrics_degrade_to_the_scan_line(
    capsys, metrics: object
) -> None:
    """One unreadable field must not traceback the dashboard."""
    print_scan_metrics(_scanned_state(metrics))

    out = capsys.readouterr().out
    assert "Scans: 3" in out
    assert "files ·" not in out


def test_numeric_codebase_metrics_still_render_the_aggregate(capsys) -> None:
    """The degradation must not swallow a healthy metrics line."""
    state = _scanned_state(
        {
            "python": {"total_files": 3, "total_loc": 900, "total_directories": 2},
            "rust": {"total_files": 1, "total_loc": 100, "total_directories": 1},
        }
    )

    print_scan_metrics(state)

    out = capsys.readouterr().out
    assert "4 files · 1,000 LOC · 3 dirs" in out
