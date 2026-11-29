"""File discovery and mapping helpers for test coverage detector."""

from __future__ import annotations

import math
import os

from amussis.base.discovery.paths import get_project_root
from amussis.engine.contracts.zones import FileZoneMap, Zone

from .heuristics import _has_testable_logic, _is_runtime_entrypoint
from .metrics import _COMPLEXITY_TIER_UPGRADE, _MIN_LOC, _file_loc, _loc_weight

# Max untested modules to report individually when there are zero tests;
# the remaining tail is charged through one aggregate rollup entry.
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


def _no_tests_issues(
    scorable: set[str],
    graph: dict,
    lang_name: str,
    complexity_map: dict[str, float] | None = None,
) -> list[dict]:
    """Generate issues when there are zero test files."""
    cmap = complexity_map or {}
    # ``scorable`` is a set, so ``-loc`` alone let the tie between equal-sized
    # files follow hash-seed set iteration. The slice below then reported a
    # different *subset* of untested modules on each run. Break the tie on the
    # path so the selection is the same on every run.
    # ``_file_loc`` has no cache, so read every file once and reuse the map
    # for the sort, the top-50 body, and the tail rollup.
    loc_by_file = {f: _file_loc(f) for f in scorable}
    by_loc = sorted(scorable, key=lambda f: (-loc_by_file[f], f))
    entries = []
    for filepath in by_loc[:_MAX_NO_TESTS_ENTRIES]:
        loc = loc_by_file[filepath]
        importer_count = graph.get(filepath, {}).get("importer_count", 0)
        is_runtime_entry = _is_runtime_entrypoint(filepath, lang_name)
        if is_runtime_entry:
            entries.append(
                {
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
                        # The file occupies real checks in the potential
                        # (``_discover_scorable_and_tests`` sums ``_loc_weight``
                        # over every scorable file), so its finding must charge
                        # that same weight. A 0.0 here made an open entrypoint
                        # read as a free pass: ``(potential - 0) / potential``
                        # stayed 1.0 while the finding was still open.
                        "loc_weight": _loc_weight(loc),
                    },
                }
            )
            continue
        complexity = cmap.get(filepath, 0)
        is_complex = complexity >= _COMPLEXITY_TIER_UPGRADE
        is_critical = importer_count >= 10 or is_complex
        tier = 2 if is_critical else 3
        kind = "untested_critical" if is_critical else "untested_module"
        detail: dict = {
            "kind": kind,
            "loc": loc,
            "importer_count": importer_count,
            "loc_weight": _loc_weight(loc),
        }
        if is_complex:
            detail["complexity_score"] = complexity
        entries.append(
            {
                "file": filepath,
                "name": "",
                "tier": tier,
                "confidence": "high",
                "summary": f"Untested module ({loc} LOC, {importer_count} importers) — no test files found",
                "detail": detail,
            }
        )
    if len(by_loc) > _MAX_NO_TESTS_ENTRIES:
        entries.append(
            _untested_tail_rollup(
                [(f, loc_by_file[f]) for f in by_loc[_MAX_NO_TESTS_ENTRIES:]],
                lang_name,
            )
        )

    return entries
