"""Next.js client-module scanners: server-only surface referenced from 'use client' modules."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.languages._framework.node.js_text import (
    code_text as _code_text,
    strip_js_ts_comments as _strip_ts_comments,
)

from .info import NextjsFrameworkInfo
from .scanners_common import (
    _NEXTJS_SERVER_ONLY_IMPORTS,
    _NEXT_NAV_IMPORT_RE,
    _has_use_client_directive,
    _is_node_builtin,
    _iter_import_specifiers,
)
from .scanners_runner import (
    imports_entry,
    line_for,
    scan_candidate_files,
    server_export_entry,
)


_NEXT_NAV_SERVER_API_CALL_RE = re.compile(r"""\b(?P<api>notFound)\s*\(""")


def _navigation_api_entry(filepath: str, content: str) -> dict | None:
    if not _has_use_client_directive(content):
        return None
    search_text = _strip_ts_comments(content)
    if not _NEXT_NAV_IMPORT_RE.search(search_text):
        return None
    code = _code_text(search_text)
    match = _NEXT_NAV_SERVER_API_CALL_RE.search(code)
    if not match:
        return None
    return {
        "file": filepath,
        "line": line_for(code, match.start()),
        "api": match.group("api"),
    }


def scan_nextjs_server_navigation_apis_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules calling server-only next/navigation APIs (notFound)."""
    if not info.uses_app_router:
        return [], 0
    return scan_candidate_files(path, probe=_navigation_api_entry)


def _server_only_imports(search_text: str) -> list[dict]:
    return [
        imp
        for imp in _iter_import_specifiers(search_text)
        if imp["module"] in _NEXTJS_SERVER_ONLY_IMPORTS
        or _is_node_builtin(imp["module"])
    ]


def _server_import_entry(filepath: str, content: str) -> dict | None:
    if not _has_use_client_directive(content):
        return None
    return imports_entry(filepath, _server_only_imports(_strip_ts_comments(content)))


def scan_nextjs_server_imports_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules importing server-only APIs (Next server modules, node built-ins)."""
    if not info.uses_app_router:
        return [], 0
    return scan_candidate_files(path, probe=_server_import_entry)


def _server_export_entry(filepath: str, content: str) -> dict | None:
    return server_export_entry(filepath, content, require_use_client=True)


def scan_nextjs_server_exports_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules exporting server-only Next.js metadata/config exports."""
    if not info.uses_app_router:
        return [], 0
    return scan_candidate_files(path, probe=_server_export_entry)
