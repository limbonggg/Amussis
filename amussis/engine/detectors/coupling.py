"""Coupling analysis: boundary violations and boundary candidates.

These detect architectural violations in codebases with shared/tools structure.
The algorithms work on any dep graph — the boundary definitions (what prefixes
constitute "shared" vs "tools") are provided by the caller.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import rel
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.discovery.file_paths import count_lines, resolve_scan_file

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CouplingEdgeCounts:
    """Explicit coupling-edge counters.

    `eligible_edges` tracks the denominator universe for a detector.
    `violating_edges` tracks only edges that violate the rule.
    """

    violating_edges: int = 0
    eligible_edges: int = 0


def _norm_path(path: str) -> str:
    """Normalize path separators for cross-platform prefix matching."""
    return path.replace("\\", "/")


def _norm_prefix(prefix: str, *, name: str) -> str:
    """Normalize a directory prefix and ensure trailing slash."""
    p = _norm_path(str(prefix).strip())
    if not p:
        raise ValueError(f"{name} must be a non-empty directory prefix")
    return p if p.endswith("/") else p + "/"


def _norm_root(path: Path) -> str:
    """Normalize project root path for absolute/relative prefix matching."""
    try:
        root = _norm_path(str(path.resolve()))
    except OSError:
        root = _norm_path(str(path))
    return root if root.endswith("/") else root + "/"


def _rel_to_root(value: str, root_norm: str) -> str:
    """Return root-relative variant (best effort) for path/prefix matching."""
    if value.startswith(root_norm):
        return value[len(root_norm) :]
    return value.lstrip("/")


def _matches_prefix(value: str, prefix: str, *, root_norm: str) -> bool:
    """Match value against prefix regardless of abs/rel shape."""
    if value.startswith(prefix):
        return True
    return _rel_to_root(value, root_norm).startswith(_rel_to_root(prefix, root_norm))


def _strip_prefix(value: str, prefix: str, *, root_norm: str) -> str:
    """Strip prefix from value while tolerating abs/rel shape differences."""
    if value.startswith(prefix):
        return value[len(prefix) :]
    value_rel = _rel_to_root(value, root_norm)
    prefix_rel = _rel_to_root(prefix, root_norm)
    if value_rel.startswith(prefix_rel):
        return value_rel[len(prefix_rel) :]
    return value


def _violating_entry(
    filepath: str,
    target: str,
    *,
    shared_prefix_norm: str,
    tools_prefix_norm: str,
    root_norm: str,
) -> tuple[dict | None, bool]:
    """Return a shared→tools violation entry and whether the edge is eligible."""
    target_norm = _norm_path(target)
    if _matches_prefix(target_norm, tools_prefix_norm, root_norm=root_norm):
        remainder = _strip_prefix(target_norm, tools_prefix_norm, root_norm=root_norm)
        tool = remainder.split("/")[0] if "/" in remainder else remainder
        return (
            {
                "file": filepath,
                "target": rel(target),
                "tool": tool,
                "direction": "shared→tools",
            },
            True,
        )
    if _matches_prefix(target_norm, shared_prefix_norm, root_norm=root_norm):
        return None, True
    return None, False


def _collect_file_violations(
    filepath: str,
    imports: Iterable[str],
    *,
    shared_prefix_norm: str,
    tools_prefix_norm: str,
    root_norm: str,
) -> tuple[list[dict], int, int]:
    entries: list[dict] = []
    violating = 0
    eligible = 0
    for target in imports:
        violation, is_eligible = _violating_entry(
            filepath,
            target,
            shared_prefix_norm=shared_prefix_norm,
            tools_prefix_norm=tools_prefix_norm,
            root_norm=root_norm,
        )
        if violation is not None:
            entries.append(violation)
            violating += 1
        if is_eligible:
            eligible += 1
    return entries, violating, eligible


def detect_coupling_violations(
    path: Path, graph: dict, shared_prefix: str, tools_prefix: str
) -> tuple[list[dict], CouplingEdgeCounts]:
    """Find files in shared/ that import from tools/ (backwards coupling)."""
    shared_prefix_norm = _norm_prefix(shared_prefix, name="shared_prefix")
    tools_prefix_norm = _norm_prefix(tools_prefix, name="tools_prefix")
    root_norm = _norm_root(path)

    violating_edges = 0
    eligible_edges = 0
    entries = []
    for filepath, entry in graph.items():
        filepath_norm = _norm_path(filepath)
        if not _matches_prefix(filepath_norm, shared_prefix_norm, root_norm=root_norm):
            continue
        file_entries, violating, eligible = _collect_file_violations(
            filepath,
            entry["imports"],
            shared_prefix_norm=shared_prefix_norm,
            tools_prefix_norm=tools_prefix_norm,
            root_norm=root_norm,
        )
        entries.extend(file_entries)
        violating_edges += violating
        eligible_edges += eligible
    return sorted(
        entries, key=lambda e: (e["file"], e["target"], e["tool"])
    ), CouplingEdgeCounts(
        violating_edges=violating_edges,
        eligible_edges=eligible_edges,
    )


def _importer_tool_analysis(
    importers: Iterable[str],
    tools_prefix_norm: str,
    root_norm: str,
) -> tuple[set[str], bool]:
    tool_areas: set[str] = set()
    has_non_tool_importer = False
    for imp in importers:
        imp_norm = _norm_path(imp)
        if _matches_prefix(imp_norm, tools_prefix_norm, root_norm=root_norm):
            remainder = _strip_prefix(imp_norm, tools_prefix_norm, root_norm=root_norm)
            tool_areas.add(remainder.split("/")[0])
        else:
            has_non_tool_importer = True
    return tool_areas, has_non_tool_importer


def _candidate_loc(filepath: str, path: Path) -> int | None:
    try:
        resolved = resolve_scan_file(filepath, scan_root=path)
        if not resolved.exists():
            raise FileNotFoundError(resolved)
        return count_lines(resolved)
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(
            logger,
            f"read coupling detector candidate {filepath}",
            exc,
        )
        return None


def _skip_boundary_candidate(
    filepath: str,
    entry: dict,
    *,
    filepath_norm: str,
    ui_prefix_norm: str,
    root_norm: str,
    skip_basenames: set[str] | None,
) -> bool:
    if skip_basenames and Path(filepath).name in skip_basenames:
        return True
    if _matches_prefix(filepath_norm, ui_prefix_norm, root_norm=root_norm):
        return True
    return entry["importer_count"] == 0


def _tools_prefix_display(tools_prefix_norm: str) -> str:
    prefix_display = tools_prefix_norm.rstrip("/")
    if Path(prefix_display).is_absolute():
        prefix_display = rel(prefix_display)
    return _norm_path(prefix_display)


def detect_boundary_candidates(
    path: Path,
    graph: dict,
    shared_prefix: str,
    tools_prefix: str,
    skip_basenames: set[str] | None = None,
) -> tuple[list[dict], int]:
    """Find shared/ files whose importers ALL come from a single tool."""
    shared_prefix_norm = _norm_prefix(shared_prefix, name="shared_prefix")
    tools_prefix_norm = _norm_prefix(tools_prefix, name="tools_prefix")
    root_norm = _norm_root(path)
    ui_prefix_norm = shared_prefix_norm + "components/ui/"
    tools_prefix_display = _tools_prefix_display(tools_prefix_norm)

    total_shared = 0
    entries = []
    for filepath, entry in graph.items():
        filepath_norm = _norm_path(filepath)
        if not _matches_prefix(filepath_norm, shared_prefix_norm, root_norm=root_norm):
            continue
        total_shared += 1
        if _skip_boundary_candidate(
            filepath,
            entry,
            filepath_norm=filepath_norm,
            ui_prefix_norm=ui_prefix_norm,
            root_norm=root_norm,
            skip_basenames=skip_basenames,
        ):
            continue

        tool_areas, has_non_tool_importer = _importer_tool_analysis(
            entry["importers"], tools_prefix_norm, root_norm
        )
        if len(tool_areas) != 1 or has_non_tool_importer:
            continue
        loc = _candidate_loc(filepath, path)
        if loc is None:
            continue
        entries.append(
            {
                "file": filepath,
                "sole_tool": f"{tools_prefix_display}/{next(iter(tool_areas))}",
                "importer_count": entry["importer_count"],
                "loc": loc,
            }
        )

    return sorted(entries, key=lambda e: (-e["loc"], e["file"])), total_shared


def detect_cross_tool_imports(
    path: Path, graph: dict, tools_prefix: str
) -> tuple[list[dict], CouplingEdgeCounts]:
    """Find tools/A files that import from tools/B (cross-tool coupling)."""
    tools_prefix_norm = _norm_prefix(tools_prefix, name="tools_prefix")
    root_norm = _norm_root(path)

    violating_edges = 0
    eligible_edges = 0
    entries = []
    for filepath, entry in graph.items():
        filepath_norm = _norm_path(filepath)
        if not _matches_prefix(filepath_norm, tools_prefix_norm, root_norm=root_norm):
            continue
        remainder = _strip_prefix(filepath_norm, tools_prefix_norm, root_norm=root_norm)
        if "/" not in remainder:
            continue
        source_tool = remainder.split("/")[0]
        for target in entry["imports"]:
            target_norm = _norm_path(target)
            if not _matches_prefix(target_norm, tools_prefix_norm, root_norm=root_norm):
                continue
            target_tool = _strip_prefix(
                target_norm, tools_prefix_norm, root_norm=root_norm
            ).split("/")[0]
            eligible_edges += 1
            if source_tool != target_tool:
                violating_edges += 1
                entries.append(
                    {
                        "file": filepath,
                        "target": rel(target),
                        "source_tool": source_tool,
                        "target_tool": target_tool,
                        "direction": "tools→tools",
                    }
                )
    return sorted(
        entries,
        key=lambda e: (
            e["source_tool"],
            e["file"],
            e["target"],
            e["target_tool"],
        ),
    ), CouplingEdgeCounts(
        violating_edges=violating_edges,
        eligible_edges=eligible_edges,
    )


__all__ = [
    "CouplingEdgeCounts",
    "detect_boundary_candidates",
    "detect_coupling_violations",
    "detect_cross_tool_imports",
]
