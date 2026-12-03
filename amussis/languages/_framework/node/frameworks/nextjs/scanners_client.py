"""Next.js client-module scanners: server-only surface referenced from 'use client' modules."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_js_ts_and_tsx_files
from amussis.languages._framework.node.js_text import (
    code_text as _code_text,
    strip_js_ts_comments as _strip_ts_comments,
)

from .info import NextjsFrameworkInfo
from .scanners_common import (
    _NEXTJS_SERVER_EXPORT_RE, _NEXTJS_SERVER_ONLY_IMPORTS, _NEXT_NAV_IMPORT_RE,
    _has_use_client_directive, _is_node_builtin, _iter_import_specifiers
)

logger = logging.getLogger(__name__)


_NEXT_NAV_SERVER_API_CALL_RE = re.compile(r"""\b(?P<api>notFound)\s*\(""")


def scan_nextjs_server_navigation_apis_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules calling server-only next/navigation APIs (notFound)."""
    if not info.uses_app_router:
        return [], 0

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

        if not _has_use_client_directive(content):
            continue

        search_text = _strip_ts_comments(content)
        if not _NEXT_NAV_IMPORT_RE.search(search_text):
            continue

        code = _code_text(search_text)
        match = _NEXT_NAV_SERVER_API_CALL_RE.search(code)
        if not match:
            continue

        line_no = code[: match.start()].count("\n") + 1
        entries.append({"file": filepath, "line": line_no, "api": match.group("api")})

    return entries, scanned


def scan_nextjs_server_imports_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules importing server-only APIs (Next server modules, node built-ins)."""
    if not info.uses_app_router:
        return [], 0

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

        if not _has_use_client_directive(content):
            continue

        search_text = _strip_ts_comments(content)
        imports = _iter_import_specifiers(search_text)
        bad: list[dict] = []
        for imp in imports:
            module = imp["module"]
            if module in _NEXTJS_SERVER_ONLY_IMPORTS or _is_node_builtin(module):
                bad.append(imp)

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


def scan_nextjs_server_exports_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules exporting server-only Next.js metadata/config exports."""
    if not info.uses_app_router:
        return [], 0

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

        if not _has_use_client_directive(content):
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
