"""Next.js directive scanners: 'use client'/'use server' placement, missing-directive, env leaks."""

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
    _CLIENT_HOOK_CALL_RE, _REACT_NAMESPACE_HOOK_CALL_RE,
    _find_misplaced_module_use_server_directive, _find_use_client_directive_anywhere,
    _has_use_client_directive, _has_use_server_directive_at_top, _is_node_builtin,
    _is_test_or_story_file, _is_under_any_root
)

logger = logging.getLogger(__name__)


_NEXT_NAV_HOOK_CALL_RE = re.compile(
    r"""\b(?:useRouter|usePathname|useSearchParams|useParams|useSelectedLayoutSegments|useSelectedLayoutSegment)\s*\("""
)


_PROCESS_ENV_DOT_RE = re.compile(r"""\bprocess\.env\.([A-Z0-9_]+)\b""")


_PROCESS_ENV_BRACKET_RE = re.compile(r"""\bprocess\.env\[\s*['"]([A-Z0-9_]+)['"]\s*\]""")


_CLIENT_ENV_ALLOWLIST: set[str] = {"NODE_ENV"}


_ASYNC_EXPORT_DEFAULT_RE = re.compile(r"""\bexport\s+default\s+async\s+(?:function\b|\()""")


_BROWSER_GLOBAL_ACCESS_RE = re.compile(
    r"""\b(?P<global>window|document|localStorage|sessionStorage|navigator)\s*(?:\.|\[)"""
)


def _is_layout_module(filepath: str) -> bool:
    name = Path(filepath).name
    return name in {"layout.tsx", "layout.ts", "layout.jsx", "layout.js"}


def scan_nextjs_error_files_missing_use_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router error boundary modules missing a 'use client' directive."""
    if not info.uses_app_router:
        return [], 0

    targets = {
        "error.tsx",
        "error.ts",
        "error.jsx",
        "error.js",
        "global-error.tsx",
        "global-error.ts",
        "global-error.jsx",
        "global-error.js",
    }
    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.app_roots):
            continue
        if Path(filepath).name not in targets:
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        if _has_use_client_directive(content):
            continue
        if _find_use_client_directive_anywhere(content) is not None:
            continue

        entries.append({"file": filepath, "line": 1, "name": Path(filepath).name})

    return entries, scanned


def scan_nextjs_use_server_not_first(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find modules where 'use server' exists but is not the first meaningful line."""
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

        if _has_use_server_directive_at_top(content):
            continue

        line_no = _find_misplaced_module_use_server_directive(content)
        if line_no is None:
            continue

        entries.append({"file": filepath, "line": line_no})

    return entries, scanned


def scan_nextjs_use_client_not_first(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules where 'use client' exists but is not the first meaningful line."""
    if not info.uses_app_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.app_roots):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        if _has_use_client_directive(content):
            continue

        line_no = _find_use_client_directive_anywhere(content)
        if line_no is None:
            continue

        entries.append({"file": filepath, "line": line_no})

    return entries, scanned


def scan_nextjs_browser_globals_missing_use_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules using browser globals without a 'use client' directive."""
    if not info.uses_app_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.app_roots):
            continue
        if filepath.endswith("/route.ts") or filepath.endswith("/route.tsx"):
            continue
        if _is_test_or_story_file(filepath):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        if _has_use_client_directive(content):
            continue

        code = _code_text(_strip_ts_comments(content))
        match = _BROWSER_GLOBAL_ACCESS_RE.search(code)
        if not match:
            continue

        line_no = code[: match.start()].count("\n") + 1
        entries.append({"file": filepath, "line": line_no, "global": match.group("global")})

    return entries, scanned


def scan_nextjs_client_layouts(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router layout modules that are marked as client components."""
    if not info.uses_app_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.app_roots):
            continue
        if not _is_layout_module(filepath):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        if _has_use_client_directive(content):
            entries.append({"file": filepath, "line": 1})

    return entries, scanned


def scan_nextjs_async_client_components(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules exporting async default components (invalid in Next.js)."""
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

        code = _code_text(_strip_ts_comments(content))
        match = _ASYNC_EXPORT_DEFAULT_RE.search(code)
        if not match:
            continue

        line_no = code[: match.start()].count("\n") + 1
        entries.append({"file": filepath, "line": line_no})

    return entries, scanned


def scan_nextjs_use_server_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules that include a 'use server' directive."""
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

        line_no = _find_misplaced_module_use_server_directive(content)
        if line_no is None:
            continue

        entries.append({"file": filepath, "line": line_no})

    return entries, scanned


def scan_rsc_missing_use_client(path: Path, info: NextjsFrameworkInfo) -> tuple[list[dict], int]:
    """Find App Router modules that appear to use client-only React hooks without 'use client'."""
    if not info.uses_app_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.app_roots):
            continue
        if _is_test_or_story_file(filepath):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        if _has_use_client_directive(content):
            continue
        if _find_use_client_directive_anywhere(content) is not None:
            continue

        code = _code_text(content)
        match = _CLIENT_HOOK_CALL_RE.search(code) or _REACT_NAMESPACE_HOOK_CALL_RE.search(code)
        if not match:
            continue

        line_no = code[: match.start()].count("\n") + 1
        hook = match.group(0).split("(")[0].strip()
        entries.append(
            {
                "file": filepath,
                "line": line_no,
                "hook": hook,
            }
        )

    return entries, scanned


def scan_nextjs_navigation_hooks_missing_use_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules using next/navigation hooks without 'use client'."""
    if not info.uses_app_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.app_roots):
            continue
        if _is_test_or_story_file(filepath):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        if _has_use_client_directive(content):
            continue
        if _find_use_client_directive_anywhere(content) is not None:
            continue

        code = _code_text(_strip_ts_comments(content))
        match = _NEXT_NAV_HOOK_CALL_RE.search(code)
        if not match:
            continue

        line_no = code[: match.start()].count("\n") + 1
        hook = match.group(0).split("(")[0].strip()
        entries.append({"file": filepath, "line": line_no, "hook": hook})

    return entries, scanned


def scan_nextjs_env_leaks_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules that reference non-NEXT_PUBLIC_* env vars via process.env."""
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

        code = _code_text(_strip_ts_comments(content))
        occurrences: list[tuple[str, int]] = []
        for m in _PROCESS_ENV_DOT_RE.finditer(code):
            name = m.group(1)
            line_no = code[: m.start()].count("\n") + 1
            occurrences.append((name, line_no))
        for m in _PROCESS_ENV_BRACKET_RE.finditer(code):
            name = m.group(1)
            line_no = code[: m.start()].count("\n") + 1
            occurrences.append((name, line_no))

        bad_occurrences = [
            (name, line_no)
            for (name, line_no) in occurrences
            if not name.startswith("NEXT_PUBLIC_") and name not in _CLIENT_ENV_ALLOWLIST
        ]
        if not bad_occurrences:
            continue

        bad_vars = sorted({name for (name, _) in bad_occurrences})
        first_line = min(line_no for (_, line_no) in bad_occurrences)
        entries.append({"file": filepath, "line": first_line, "vars": bad_vars})

    return entries, scanned
