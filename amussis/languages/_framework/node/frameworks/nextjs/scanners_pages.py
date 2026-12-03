"""Next.js Pages Router scanners: pages-tree integrity and App Router leakage."""

from __future__ import annotations

import logging
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_js_ts_and_tsx_files
from amussis.languages._framework.node.js_text import (
    code_text as _code_text,
    strip_js_ts_comments as _strip_ts_comments,
)

from .info import NextjsFrameworkInfo
from .scanners_common import (
    _NEXTJS_SERVER_EXPORT_RE, _NEXTJS_SERVER_ONLY_IMPORTS,
    _ROUTE_HANDLER_HTTP_EXPORT_RE, _is_under_any_root, _iter_import_specifiers
)

logger = logging.getLogger(__name__)


def _is_pages_document_module(filepath: str) -> bool:
    name = Path(filepath).name
    return name.startswith("_document.")


def scan_nextjs_next_document_misuse(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find next/document imports outside Pages Router `_document.*`."""
    entries: list[dict] = []
    scanned = 0

    for filepath in find_js_ts_and_tsx_files(path):
        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        search_text = _strip_ts_comments(content)
        bad_lines: list[int] = []
        for imp in _iter_import_specifiers(search_text):
            if imp["module"] != "next/document":
                continue

            allowed = info.uses_pages_router and _is_under_any_root(filepath, info.pages_roots) and _is_pages_document_module(filepath)
            if not allowed:
                bad_lines.append(imp["line"])

        if bad_lines:
            entries.append({"file": filepath, "line": min(bad_lines)})

    return entries, scanned


def scan_nextjs_server_modules_in_pages_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router modules importing App Router server-only Next.js modules."""
    if not info.uses_pages_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0

    def _is_pages_api_route(fp: str) -> bool:
        for root in info.pages_roots:
            prefix = root.rstrip("/") + "/api/"
            if fp.startswith(prefix) or fp == (root.rstrip("/") + "/api"):
                return True
        return False

    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.pages_roots):
            continue
        if _is_pages_api_route(filepath):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        search_text = _strip_ts_comments(content)
        imports = _iter_import_specifiers(search_text)
        bad = [imp for imp in imports if imp["module"] in _NEXTJS_SERVER_ONLY_IMPORTS]
        if not bad:
            continue

        entries.append(
            {
                "file": filepath,
                "line": bad[0]["line"],
                "imports": bad,
                "modules": sorted({b["module"] for b in bad}),
            }
        )

    return entries, scanned


def scan_nextjs_pages_api_route_handlers(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router API routes using App Router route handler patterns (export GET/POST/etc)."""
    if not info.uses_pages_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0

    def _is_pages_api_route(fp: str) -> bool:
        for root in info.pages_roots:
            prefix = root.rstrip("/") + "/api/"
            if fp.startswith(prefix) or fp == (root.rstrip("/") + "/api"):
                return True
        return False

    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.pages_roots):
            continue
        if not _is_pages_api_route(filepath):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        search_text = _strip_ts_comments(content)
        code = _code_text(search_text)
        match = _ROUTE_HANDLER_HTTP_EXPORT_RE.search(code)
        if not match:
            continue

        line_no = code[: match.start()].count("\n") + 1
        entries.append({"file": filepath, "line": line_no, "method": match.group(1)})

    return entries, scanned


def scan_nextjs_app_router_exports_in_pages_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router modules exporting App Router metadata/config exports."""
    if not info.uses_pages_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.pages_roots):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        search_text = _strip_ts_comments(content)
        matches: list[dict] = []
        for m in _NEXTJS_SERVER_EXPORT_RE.finditer(search_text):
            name = m.group("const_name") or m.group("fn_name") or ""
            if not name:
                continue
            line_no = search_text[: m.start()].count("\n") + 1
            matches.append({"name": name, "line": line_no})
        if not matches:
            continue

        entries.append(
            {
                "file": filepath,
                "line": matches[0]["line"],
                "exports": matches,
                "names": sorted({mm["name"] for mm in matches}),
            }
        )

    return entries, scanned


def scan_mixed_router_layout(info: NextjsFrameworkInfo) -> list[dict]:
    """Project-level check: both App Router and Pages Router present."""
    if not (info.uses_app_router and info.uses_pages_router):
        return []
    return [
        {
            "file": info.package_json_relpath or "package.json",
            "app_roots": list(info.app_roots),
            "pages_roots": list(info.pages_roots),
        }
    ]
