"""File discovery and mapping helpers for test coverage detector."""

from __future__ import annotations

import math
import os

from amussis.base.discovery.paths import get_project_root
from amussis.engine.contracts.zones import FileZoneMap, Zone

from .heuristics import _has_testable_logic, _is_runtime_entrypoint
from .metrics import _COMPLEXITY_TIER_UPGRADE, _MIN_LOC, _file_loc, _loc_weight

_MAX_NO_TESTS_ENTRIES = 50


def _untested_tail_rollup(tail_locs: list[tuple[str, int]], lang_name: str) -> dict:
    """Aggregate the un-emitted tail into one entry that charges its real weight.

    ``potential`` (``_discover_scorable_and_tests``) sums
    ``min(sqrt(loc), 50)`` over *every* scorable file, so the files past the
    top-``_MAX_NO_TESTS_ENTRIES`` cut occupy real checks. Emitting one issue
    per tail file would flood the list; emitting none lets the tail score as
    a free pass. This entry charges the tail's summed loc weight once, so the
    score stays honest without growing the list.

    Field choices are forced by the scoring unit:

    * ``file`` is ``"."`` — the always-in-scan-scope sentinel
      (``_state/scope.issue_in_scan_scope``). A real tail-file path would
      mint a fresh issue id on every tail-boundary change; each orphaned id
      then auto-resolves with ``resolution_kind=None`` and counts against
      strict forever. A synthetic marker path would instead drop out of
      scope on a narrowed rescan while its tail still occupies the
      potential — the free pass returns. The tail's largest module stays
      visible in ``detail["tail_anchor"]``.
    * ``detail`` carries ``loc_weight`` = the *sum of per-file weights* and
      never ``loc``: ``detection._loc_file_weight`` prefers ``loc`` and runs
      it through ``min(sqrt(loc), 50)``, which cannot express a sum of
      square roots (the function is concave). The raw total lands in
      ``tail_loc`` for reporting only.
    * ``name`` embeds the language so two languages' rollups sharing the
      ``"."`` key never collide in the ``detector::file::name`` issue id;
      the ``tail_rollup_`` prefix keeps the short id distinct from the
      ``untested_*`` per-file names (``short_issue_id`` truncates the id
      suffix to 8 chars).
    """
    tail_loc = sum(loc for _, loc in tail_locs)
    tail_weight = sum(_loc_weight(loc) for _, loc in tail_locs)
    tail_anchor = tail_locs[0][0]
    return {
        "file": ".",
        "name": f"tail_rollup_{lang_name}",
        "tier": 3,
        "confidence": "high",
        "summary": (
            f"... and {len(tail_locs)} more untested modules "
            f"({tail_loc} LOC total) — no test files found"
        ),
        "detail": {
            "kind": "untested_tail_rollup",
            "tail_file_count": len(tail_locs),
            "tail_loc": tail_loc,
            "tail_anchor": tail_anchor,
            "loc_weight": tail_weight,
        },
    }


def _normalize_graph_paths(graph: dict) -> dict:
    """Normalize graph paths to relative paths."""
    root_prefix = str(get_project_root()) + os.sep

    def _to_rel(path: str) -> str:
        return path[len(root_prefix) :] if path.startswith(root_prefix) else path

    needs_norm = any(k.startswith(root_prefix) for k in graph)
    if not needs_norm:
        return graph

    norm_graph: dict = {}
    for key, value in graph.items():
        rel_key = _to_rel(key)
        norm_graph[rel_key] = {
            **value,
            "imports": {_to_rel(imp) for imp in value.get("imports", set())},
        }
    return norm_graph


def _discover_scorable_and_tests(
    *,
    graph: dict,
    zone_map: FileZoneMap,
    lang_name: str,
    extra_test_files: set[str] | None,
) -> tuple[set[str], set[str], set[str], int]:
    """Return (production_files, test_files, scorable_files, potential)."""
    root_prefix = str(get_project_root()) + os.sep

    def _to_rel(path: str) -> str:
        return path[len(root_prefix) :] if path.startswith(root_prefix) else path

    all_files = zone_map.all_files()
    production_files = set(zone_map.include_only(all_files, Zone.PRODUCTION, Zone.SCRIPT))
    test_files = set(zone_map.include_only(all_files, Zone.TEST))

    if extra_test_files:
        test_files |= {_to_rel(f) for f in extra_test_files}

    scorable = {
        filepath
        for filepath in production_files
        if _file_loc(filepath) >= _MIN_LOC and _has_testable_logic(filepath, lang_name)
    }

    potential = round(sum(min(math.sqrt(_file_loc(f)), 50) for f in scorable))
    return production_files, test_files, scorable, potential


def _runtime_entrypoint_issue(
    filepath: str, loc: int, importer_count: int
) -> dict:
    return {
        "file": filepath,
        "name": "runtime_entrypoint_no_direct_tests",
        "tier": 3,
        "confidence": "medium",
        "summary": (
            f"Runtime entrypoint ({loc} LOC, {importer_count} importers) — "
            "externally invoked; no direct tests found"
        ),
        "detail": {
            "kind": "runtime_entrypoint_no_direct_tests",
            "loc": loc,
            "importer_count": importer_count,
            "loc_weight": _loc_weight(loc),
        },
    }


def _untested_tier_and_kind(
    importer_count: int, complexity: float
) -> tuple[int, str]:
    is_critical = importer_count >= 10 or complexity >= _COMPLEXITY_TIER_UPGRADE
    if is_critical:
        return 2, "untested_critical"
    return 3, "untested_module"


def _untested_module_issue(
    filepath: str, loc: int, importer_count: int, complexity: float
) -> dict:
    tier, kind = _untested_tier_and_kind(importer_count, complexity)
    detail: dict = {
        "kind": kind,
        "loc": loc,
        "importer_count": importer_count,
        "loc_weight": _loc_weight(loc),
    }
    if complexity >= _COMPLEXITY_TIER_UPGRADE:
        detail["complexity_score"] = complexity
    return {
        "file": filepath,
        "name": "",
        "tier": tier,
        "confidence": "high",
        "summary": f"Untested module ({loc} LOC, {importer_count} importers) — no test files found",
        "detail": detail,
    }


def _no_tests_issues(
    scorable: set[str],
    graph: dict,
    lang_name: str,
    complexity_map: dict[str, float] | None = None,
) -> list[dict]:
    """Generate issues when there are zero test files."""
    cmap: dict[str, float] = complexity_map or {}
    loc_by_file = {f: _file_loc(f) for f in scorable}
    by_loc = sorted(scorable, key=lambda f: (-loc_by_file[f], f))
    entries: list[dict] = []
    for filepath in by_loc[:_MAX_NO_TESTS_ENTRIES]:
        loc = loc_by_file[filepath]
        importer_count = graph.get(filepath, {}).get("importer_count", 0)
        if _is_runtime_entrypoint(filepath, lang_name):
            entries.append(_runtime_entrypoint_issue(filepath, loc, importer_count))
        else:
            entries.append(
                _untested_module_issue(
                    filepath, loc, importer_count, cmap.get(filepath, 0)
                )
            )
    if len(by_loc) > _MAX_NO_TESTS_ENTRIES:
        entries.append(
            _untested_tail_rollup(
                [(f, loc_by_file[f]) for f in by_loc[_MAX_NO_TESTS_ENTRIES:]],
                lang_name,
            )
        )

    return entries
