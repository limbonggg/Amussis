"""Primitives shared by the Next.js framework scanner modules."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.paths import get_project_root

from amussis.languages._framework.node.js_text import (
    strip_js_ts_comments as _strip_ts_comments,
)


_NON_MODULE_MARKERS = (".test.", ".spec.", ".stories.", "/__tests__/", "/__mocks__/")


def _is_test_or_story_file(filepath: str) -> bool:
    normalized = filepath.replace("\\", "/")
    return any(marker in normalized for marker in _NON_MODULE_MARKERS)


_USE_CLIENT_RE = re.compile(
    r"""^(?:'use client'|"use client")\s*;?\s*(?://.*)?$"""
)


_MODULE_SPECIFIER_RE = re.compile(
    r"""(?:from\s+['"](?P<from>[^'"]+)['"]|require\(\s*['"](?P<require>[^'"]+)['"]\s*\)|import\(\s*['"](?P<import>[^'"]+)['"]\s*\))"""
)


_NEXT_NAV_IMPORT_RE = re.compile(
    r"""(?:from\s+['"]next/navigation['"]|require\(\s*['"]next/navigation['"]\s*\)|import\(\s*['"]next/navigation['"]\s*\))"""
)


_CLIENT_HOOK_CALL_RE = re.compile(
    r"""\b(?:useState|useEffect|useLayoutEffect|useReducer|useRef|useContext|useTransition|useDeferredValue|useImperativeHandle|useSyncExternalStore|useMemo|useCallback|useId|useInsertionEffect)\s*\("""
)


_REACT_NAMESPACE_HOOK_CALL_RE = re.compile(
    r"""\bReact\.(?:useState|useEffect|useLayoutEffect|useReducer|useRef|useContext|useTransition|useDeferredValue|useImperativeHandle|useSyncExternalStore|useMemo|useCallback|useId|useInsertionEffect)\s*\("""
)


_NEXTJS_SERVER_ONLY_IMPORTS: set[str] = {
    "next/headers",
    "next/server",
    "next/cache",
    "server-only",
}


_NODE_BUILTIN_MODULES: set[str] = {
    "assert",
    "buffer",
    "child_process",
    "cluster",
    "crypto",
    "dgram",
    "dns",
    "events",
    "fs",
    "http",
    "https",
    "module",
    "net",
    "os",
    "path",
    "perf_hooks",
    "process",
    "stream",
    "timers",
    "tls",
    "tty",
    "url",
    "util",
    "vm",
    "worker_threads",
    "zlib",
}


_NEXTJS_SERVER_EXPORT_RE = re.compile(
    r"""\bexport\s+(?:(?:const|let|var)\s+(?P<const_name>metadata|revalidate|dynamic|runtime|fetchCache|preferredRegion|maxDuration|dynamicParams|metadataBase|viewport|experimental_ppr)\b|(?:async\s+)?function\s+(?P<fn_name>generateMetadata|generateStaticParams|generateViewport)\b)"""
)


_USE_SERVER_LINE_RE = re.compile(r"""^\s*(?:'use server'|"use server")\s*;?\s*(?://.*)?$""")


_DIRECTIVE_LINE_RE = re.compile(r"""^\s*(?:'[^']*'|"[^"]*")\s*;?\s*(?://.*)?$""")


_ROUTE_HANDLER_HTTP_EXPORT_RE = re.compile(
    r"""\bexport\s+(?:async\s+)?function\s+(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b"""
)


def _directive_line_text(line: str, *, at_file_start: bool) -> str:
    """Normalize whitespace and an optional initial BOM for directive parsing."""
    if at_file_start:
        line = line.removeprefix("\ufeff")
    return line.strip()


def _has_use_server_directive_at_top(content: str) -> bool:
    first = _first_meaningful_line(content.splitlines())
    return bool(first and _USE_SERVER_LINE_RE.match(first))


def _scan_meaningful_line(
    s: str, in_block_comment: bool
) -> tuple[str | None, bool]:
    """Analyze one non-empty line; return its candidate text and block state."""
    if in_block_comment:
        end = s.find("*/")
        if end == -1:
            return None, True
        s = s[end + 2 :].strip()
        in_block_comment = False
    if s.startswith("//"):
        return None, False
    if s.startswith("/*"):
        end = s.find("*/", 2)
        if end == -1:
            return None, True
        s = s[end + 2 :].strip()
    return s, False


def _first_meaningful_line(lines: list[str]) -> str | None:
    """Return the first non-empty, non-comment-only line."""
    in_block_comment = False
    for index, line in enumerate(lines[:80]):
        s = _directive_line_text(line, at_file_start=index == 0)
        if not s:
            continue
        candidate, in_block_comment = _scan_meaningful_line(s, in_block_comment)
        if candidate:
            return candidate
    return None


def _has_use_client_directive(content: str) -> bool:
    first = _first_meaningful_line(content.splitlines())
    return bool(first and _USE_CLIENT_RE.match(first))


def _find_use_client_directive_anywhere(content: str) -> int | None:
    for idx, line in enumerate(content.splitlines()[:120], start=1):
        if _USE_CLIENT_RE.match(
            _directive_line_text(line, at_file_start=idx == 1)
        ):
            return idx
    return None


def _is_under_any_root(filepath: str, roots: tuple[str, ...]) -> bool:
    return any(filepath == root or filepath.startswith(root.rstrip("/") + "/") for root in roots)


def _iter_import_specifiers(search_text: str) -> list[dict]:
    matches: list[dict] = []
    for match in _MODULE_SPECIFIER_RE.finditer(search_text):
        module = match.group("from") or match.group("require") or match.group("import") or ""
        if not module:
            continue
        line_no = search_text[: match.start()].count("\n") + 1
        matches.append({"module": module, "line": line_no})
    return matches


def _is_node_builtin(module: str) -> bool:
    raw = module[5:] if module.startswith("node:") else module
    base = raw.split("/", 1)[0]
    return base in _NODE_BUILTIN_MODULES


def _check_prologue_line(
    stripped: str,
    first_directive: str | None,
    idx: int,
) -> tuple[bool, str | None, int | None]:
    """Process one directive-prologue line.

    Returns ``(still_in_prologue, first_directive, violation_index)``.
    """
    if not _DIRECTIVE_LINE_RE.match(stripped):
        return False, first_directive, None
    if first_directive is None:
        first_directive = stripped
    if _USE_SERVER_LINE_RE.match(stripped) and first_directive != stripped:
        return True, first_directive, idx
    return True, first_directive, None


def _is_module_level_use_server(line: str, stripped: str) -> bool:
    return line == line.lstrip() and bool(_USE_SERVER_LINE_RE.match(stripped))


def _find_misplaced_module_use_server_directive(content: str) -> int | None:
    """Find module-level 'use server' directives that are not first.

    Intentionally ignores nested inline server actions where `'use server'` is
    inside a function body (valid Next.js pattern).
    """
    search_text = _strip_ts_comments(content)
    first_directive: str | None = None
    in_prologue = True

    for idx, line in enumerate(search_text.splitlines()[:300], start=1):
        stripped = _directive_line_text(line, at_file_start=idx == 1)
        if not stripped:
            continue

        if in_prologue:
            in_prologue, first_directive, violation = _check_prologue_line(
                stripped, first_directive, idx
            )
            if violation is not None:
                return violation
            if in_prologue:
                continue

        if _is_module_level_use_server(line, stripped):
            return idx

    return None


logger = logging.getLogger(__name__)


def _read_candidate(filepath: str) -> str | None:
    """Read one Next.js candidate source, or None when unreadable.

    Central read policy: resolve repository-relative candidates against the
    project root and treat unreadable/undecodable files as a debug-level skip
    instead of aborting the scanner.
    """
    try:
        full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
        return full.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
        return None
