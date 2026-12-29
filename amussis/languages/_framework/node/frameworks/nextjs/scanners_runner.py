"""Shared candidate-file loop and export matcher for Next.js scanners."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from amussis.base.discovery.source import find_js_ts_and_tsx_files
from amussis.languages._framework.node.js_text import (
    strip_js_ts_comments as _strip_ts_comments,
)

from .info import NextjsFrameworkInfo
from .scanners_common import (
    _NEXTJS_SERVER_EXPORT_RE,
    _has_use_client_directive,
    _is_under_any_root,
    _read_candidate,
)


def line_for(text: str, offset: int) -> int:
    """Return the 1-based line number containing ``offset`` in ``text``."""
    return text[:offset].count("\n") + 1


def server_export_matches(search_text: str) -> list[dict]:
    """Find server-only Next.js metadata/config exports with their line numbers."""
    matches: list[dict] = []
    for match in _NEXTJS_SERVER_EXPORT_RE.finditer(search_text):
        name = match.group("const_name") or match.group("fn_name")
        if name:
            matches.append({"name": name, "line": line_for(search_text, match.start())})
    return matches


def imports_entry(filepath: str, imports: list[dict]) -> dict | None:
    """Build the common server-import finding shape, or None when empty."""
    if not imports:
        return None
    return {
        "file": filepath,
        "line": imports[0]["line"],
        "imports": imports,
        "modules": sorted({imp["module"] for imp in imports}),
    }


def server_export_entry(
    filepath: str, content: str, *, require_use_client: bool = False
) -> dict | None:
    """Find server-only exports and build the common finding shape."""
    if require_use_client and not _has_use_client_directive(content):
        return None
    matches = server_export_matches(_strip_ts_comments(content))
    if not matches:
        return None
    return {
        "file": filepath,
        "line": matches[0]["line"],
        "exports": matches,
        "names": sorted({match["name"] for match in matches}),
    }


def _accepted_files(
    path: Path, accept: Callable[[str], bool] | None
) -> list[str]:
    files = find_js_ts_and_tsx_files(path)
    if accept is None:
        return files
    return [filepath for filepath in files if accept(filepath)]


def scan_candidate_files(
    path: Path,
    *,
    probe: Callable[[str, str], dict | None],
    accept: Callable[[str], bool] | None = None,
) -> tuple[list[dict], int]:
    """Run ``probe`` on every accepted readable candidate file.

    ``scanned`` counts accepted files before reading so an unreadable file
    still counts as checked, matching each scanner's coverage contract.
    """
    entries: list[dict] = []
    files = _accepted_files(path, accept)
    for filepath in files:
        content = _read_candidate(filepath)
        if content is None:
            continue
        entry = probe(filepath, content)
        if entry is not None:
            entries.append(entry)
    return entries, len(files)


def scan_router_files(
    path: Path,
    info: NextjsFrameworkInfo,
    *,
    router: Literal["app", "pages"],
    probe: Callable[[str, str], dict | None],
    accept: Callable[[str], bool] | None = None,
) -> tuple[list[dict], int]:
    """Scan files under the requested Next.js router tree when it is present."""
    if router == "app":
        enabled, roots = info.uses_app_router, info.app_roots
    elif router == "pages":
        enabled, roots = info.uses_pages_router, info.pages_roots
    else:
        raise ValueError(f"unsupported Next.js router: {router!r}")
    if not enabled:
        return [], 0

    def matches(filepath: str) -> bool:
        if not _is_under_any_root(filepath, roots):
            return False
        return accept is None or accept(filepath)

    return scan_candidate_files(path, accept=matches, probe=probe)
