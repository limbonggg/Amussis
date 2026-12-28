"""Structural-area reporting helpers for status output."""

from __future__ import annotations

from collections import defaultdict

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.discovery.paths import get_area
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.state_ops import path_scoped_issues
from amussis.state_ops import is_assessment_request
from amussis.state_io import work_items_of


def _is_structural_issue(issue: dict) -> bool:
    return (
        issue["tier"] in (3, 4)
        and issue["status"] in (Status.OPEN, Status.WONTFIX)
        and not is_assessment_request(issue)
    )


def _issues_by_area(structural: list[dict]) -> dict[str, list]:
    areas: dict[str, list] = defaultdict(list)
    for issue in structural:
        area = get_area(str(issue.get("file", "")))
        if area == "(unknown)":
            # Fileless persisted work has no directory to decompose, and the
            # workflow below cannot target the placeholder.  Rendering that row
            # sent agents to create a task doc for a directory that does not
            # exist; it carries no usable structural signal.
            continue
        areas[area].append(issue)
    return areas


def collect_structural_areas(
    state: dict,
) -> list[tuple[str, list]] | None:
    """Collect file-backed T3/T4 structural issues grouped by area.

    Assessment requests (``subjective_review`` items) are T4 and open, but they
    are review work with no project file — ``file`` is ``"."``.  They do not
    belong to any directory area, and the workflow this panel prints
    (``amussis show <area>``) cannot target them; bucketing them under the
    ``(unknown)`` row told agents to decompose a directory that does not exist
    instead of running ``review --prepare``.  Items that still resolve to
    ``(unknown)`` are skipped for the same reason.
    """
    issues = path_scoped_issues(
        (work_items_of(state) or coerce_mapping(state.get("issues"))), scan_path_of(state)
    )
    structural = [issue for issue in issues.values() if _is_structural_issue(issue)]
    if len(structural) < 5:
        return None

    areas = _issues_by_area(structural)
    if len(areas) < 2:
        return None

    return sorted(areas.items(), key=lambda pair: -sum(f["tier"] for f in pair[1]))


def build_area_rows(
    sorted_areas: list[tuple[str, list]],
    *,
    max_areas: int = 15,
) -> list[list[str]]:
    """Build table rows from sorted area issues."""
    rows: list[list[str]] = []
    for area, area_issues in sorted_areas[:max_areas]:
        t3 = sum(1 for issue in area_issues if issue["tier"] == 3)
        t4 = sum(1 for issue in area_issues if issue["tier"] == 4)
        open_count = sum(1 for issue in area_issues if issue["status"] == Status.OPEN)
        debt_count = sum(1 for issue in area_issues if issue["status"] == Status.WONTFIX)
        weight = sum(issue["tier"] for issue in area_issues)
        rows.append(
            [
                safe_display(area, limit=0),
                str(len(area_issues)),
                f"T3:{t3} T4:{t4}",
                str(open_count),
                str(debt_count),
                str(weight),
            ]
        )
    return rows


def render_area_workflow(
    sorted_areas: list[tuple[str, list]],
    *,
    max_areas: int = 15,
) -> None:
    """Print overflow count and workflow instructions for structural work."""
    remaining = len(sorted_areas) - max_areas
    if remaining > 0:
        print(colorize(f"\n  ... and {remaining} more areas", "dim"))

    print(colorize("\n  Workflow:", "dim"))
    # The table counts open and wontfix together, so the command must show
    # both: `--status wontfix` alone renders nothing for an all-open area, and
    # `--status open` hides the debt column the operator is about to plan.
    print(colorize("    1. amussis show <area> --status all --top 50", "dim"))
    print(
        colorize(
            "    2. Create tasks/<date>-<area-name>.md with decomposition plan",
            "dim",
        )
    )
    print(
        colorize("    3. Farm each task doc to a sub-agent for implementation", "dim")
    )
    print()


__all__ = [
    "build_area_rows",
    "collect_structural_areas",
    "render_area_workflow",
]
