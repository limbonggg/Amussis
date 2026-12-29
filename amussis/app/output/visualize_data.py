"""Data collection and tree-building helpers for visualization output."""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.state_io import work_items_of
import amussis.languages.framework as lang_api
from amussis.base.discovery.file_paths import rel_to_project, resolve_scan_file
from amussis.base.discovery.source import find_source_files
from amussis.base.output.fallbacks import (
    log_best_effort_failure,
    warn_best_effort,
)
from amussis.base.project_root import get_project_root

logger = logging.getLogger(__name__)

_RECOVERABLE_LANG_RESOLUTION_ERRORS = (
    ImportError,
    ValueError,
    TypeError,
    AttributeError,
    OSError,
    RuntimeError,
)


def _warn_visualization_fallback(warned: bool, message: str) -> bool:
    if not warned:
        warn_best_effort(message)
    return True


def _try_load_visualization_lang(root: Path, warned: bool):
    """Try one search root; return ``(handled, resolved_lang, warned)``."""
    try:
        detected = lang_api.auto_detect_lang(root)
    except _RECOVERABLE_LANG_RESOLUTION_ERRORS as exc:
        log_best_effort_failure(
            logger,
            f"auto-detect visualization language for {root}",
            exc,
        )
        warned = _warn_visualization_fallback(
            warned,
            "Could not auto-detect language plugins for visualization; "
            f"using fallback source discovery ({type(exc).__name__}: {exc}).",
        )
        return False, None, warned
    if not detected:
        return False, None, warned
    try:
        return True, lang_api.get_lang(detected), warned
    except _RECOVERABLE_LANG_RESOLUTION_ERRORS as exc:
        log_best_effort_failure(
            logger,
            f"load visualization language plugin '{detected}'",
            exc,
        )
        warned = _warn_visualization_fallback(
            warned,
            "Visualization language plugin failed to load; using fallback source discovery "
            f"({type(exc).__name__}: {exc}).",
        )
        return False, None, warned


def _resolve_visualization_lang(path: Path, lang):
    """Resolve language config for visualization if not already provided."""
    if lang:
        return lang

    search_roots = [path if path.is_dir() else path.parent]
    search_roots.extend(search_roots[0].parents)
    warned = False
    for root in search_roots:
        handled, resolved_lang, warned = _try_load_visualization_lang(root, warned)
        if handled:
            return resolved_lang
    return None


def _fallback_source_files(path: Path) -> list[str]:
    """Collect source files using extensions from all registered language plugins."""
    extensions: set[str] = set()
    warned = False
    for lang_name in lang_api.available_langs():
        try:
            cfg = lang_api.get_lang(lang_name)
        except _RECOVERABLE_LANG_RESOLUTION_ERRORS as exc:
            log_best_effort_failure(
                logger,
                f"load fallback visualization language plugin '{lang_name}'",
                exc,
            )
            if not warned:
                warned = True
                warn_best_effort(
                    "Some language plugins could not be loaded for visualization fallback; using available plugins only "
                    f"({type(exc).__name__}: {exc})."
                )
            continue
        extensions.update(cfg.extensions)
    if not extensions:
        return []
    return find_source_files(path, sorted(extensions))


def _collect_file_data(path: Path, lang=None) -> list[dict]:
    """Collect LOC for all source files using the language's file finder."""
    resolved_lang = _resolve_visualization_lang(path, lang)
    if resolved_lang and resolved_lang.file_finder:
        source_files = resolved_lang.file_finder(path)
    else:
        source_files = _fallback_source_files(path)
    files = []
    warned_read_failure = False
    for filepath in source_files:
        try:
            p = resolve_scan_file(filepath, scan_root=path)
            content = p.read_text()
            loc = len(content.splitlines())
            files.append(
                {
                    "path": rel_to_project(filepath),
                    "abs_path": str(p.resolve()),
                    "loc": loc,
                }
            )
        except (OSError, UnicodeDecodeError) as exc:
            log_best_effort_failure(
                logger, f"read visualization source file {filepath}", exc
            )
            if not warned_read_failure:
                warned_read_failure = True
                warn_best_effort(
                    "Some visualization source files could not be read; output may be incomplete."
                )
            continue
    return files


def _scan_target_parts(scan_path: Path | None) -> list[str]:
    """Project-relative segments of the scan target.

    Discovery anchors a relative scan path at the project root
    (``find_source_files``), so the prefix uses ``rel_to_project`` -- the same
    coordinate system as the file keys -- never the CWD-anchored ``rel``.
    """
    if scan_path is None:
        return []
    return [
        part
        for part in rel_to_project(scan_path).split("/")
        if part not in ("", ".")
    ]


def _scan_root_name(scan_path: Path | None) -> str:
    """Basename of the scan target in project-root coordinates."""
    if scan_path is None:
        return ""
    parts = _scan_target_parts(scan_path)
    return parts[-1] if parts else get_project_root().name


def _relative_tree_parts(file_path: str, scan_prefix: list[str]) -> list[str]:
    parts = file_path.split("/")
    if (
        scan_prefix
        and len(parts) > len(scan_prefix)
        and parts[: len(scan_prefix)] == scan_prefix
    ):
        return parts[len(scan_prefix):]
    if parts and parts[0] == "src":
        return parts[1:]
    return parts


def _insert_tree_path(root: dict, parts: list[str]) -> dict:
    node = root
    for part in parts[:-1]:
        if part not in node["children"]:
            node["children"][part] = {"name": part, "children": {}}
        node = node["children"][part]
    return node


def _tree_file_node(
    f: dict,
    dep_graph: dict,
    issues_by_file: dict,
    filename: str,
) -> dict:
    resolved = f["abs_path"]
    dep_entry = dep_graph.get(resolved, {"import_count": 0, "importer_count": 0})
    file_issues = issues_by_file.get(f["path"], [])
    open_issues = [ff for ff in file_issues if ff.get("status") == Status.OPEN]
    return {
        "name": filename,
        "path": f["path"],
        "loc": max(f["loc"], 1),
        "fan_in": dep_entry.get("importer_count", 0),
        "fan_out": dep_entry.get("import_count", 0),
        "issues_total": len(file_issues),
        "issues_open": len(open_issues),
        "issue_summaries": [ff.get("summary", "") for ff in open_issues[:20]],
    }


def _keep_tree_node(node: dict) -> bool:
    return "loc" in node or ("children" in node and bool(node["children"]))


def _to_children_array(node: dict[str, Any]) -> None:
    if "children" not in node or not isinstance(node["children"], dict):
        return
    children = list(node["children"].values())
    for child in children:
        _to_children_array(child)
    node["children"] = [c for c in children if _keep_tree_node(c)]


def _build_tree(
    files: list[dict],
    dep_graph: dict,
    issues_by_file: dict,
    scan_path: Path | None = None,
) -> dict:
    """Build nested tree structure for D3 treemap.

    The root is named for the scan target (``.`` resolves to the project
    directory), never a hardcoded ``src``: a library-rooted project renders
    under its own root. Discovery paths stay project-root relative, so the
    scan target's own prefix is stripped before a file is inserted under
    that root -- otherwise ``tree --path pkg`` renders ``pkg/pkg/``. A
    genuine leading ``src`` segment remains the fallback virtual source root
    for a root scan (or a path discovery did not anchor under the target).
    """
    root_name = _scan_root_name(scan_path)
    scan_prefix = _scan_target_parts(scan_path)
    root: dict = {"name": root_name or "src", "children": {}}

    for f in files:
        parts = _relative_tree_parts(f["path"], scan_prefix)
        node = _insert_tree_path(root, parts)
        filename = parts[-1]
        node["children"][filename] = _tree_file_node(
            f, dep_graph, issues_by_file, filename
        )

    _to_children_array(root)
    return root


def _build_dep_graph_for_path(path: Path, lang) -> dict:
    """Build dependency graph using the resolved language plugin."""
    resolved_lang = _resolve_visualization_lang(path, lang)
    if resolved_lang and resolved_lang.build_dep_graph:
        try:
            return resolved_lang.build_dep_graph(path)
        except (
            OSError,
            UnicodeDecodeError,
            ValueError,
            RuntimeError,
            TypeError,
        ) as exc:
            log_best_effort_failure(logger, "build visualization dependency graph", exc)
            warn_best_effort(
                "Could not build visualization dependency graph; showing file-only view."
            )
    return {}


def _issues_by_file(state: dict | None) -> dict[str, list]:
    """Group issues from state by file path."""
    result: dict[str, list] = defaultdict(list)
    work_items = (work_items_of(state) or coerce_mapping(state.get("issues"))) if state else {}
    if work_items:
        for f in work_items.values():
            result[f["file"]].append(f)
    return result


__all__ = [
    "_build_dep_graph_for_path",
    "_build_tree",
    "_collect_file_data",
    "_fallback_source_files",
    "_issues_by_file",
    "_resolve_visualization_lang",
    "_scan_root_name",
    "_scan_target_parts",
]
