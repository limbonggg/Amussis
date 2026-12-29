"""Next.js directive scanners: 'use client'/'use server' placement, missing-directive, env leaks."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.languages._framework.node.js_text import (
    code_text as _code_text,
    strip_js_ts_comments as _strip_ts_comments,
)

from .info import NextjsFrameworkInfo
from .scanners_common import (
    _CLIENT_HOOK_CALL_RE,
    _REACT_NAMESPACE_HOOK_CALL_RE,
    _find_misplaced_module_use_server_directive,
    _find_use_client_directive_anywhere,
    _has_use_client_directive,
    _has_use_server_directive_at_top,
    _is_test_or_story_file,
    _is_under_any_root,
)
from .scanners_runner import line_for, scan_candidate_files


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

    def accept(filepath: str) -> bool:
        return (
            _is_under_any_root(filepath, info.app_roots)
            and Path(filepath).name in targets
        )

    def probe(filepath: str, content: str) -> dict | None:
        if _has_use_client_directive(content):
            return None
        if _find_use_client_directive_anywhere(content) is not None:
            return None
        return {"file": filepath, "line": 1, "name": Path(filepath).name}

    return scan_candidate_files(path, accept=accept, probe=probe)


def scan_nextjs_use_server_not_first(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find modules where 'use server' exists but is not the first meaningful line."""
    del info

    def probe(filepath: str, content: str) -> dict | None:
        if _has_use_server_directive_at_top(content):
            return None
        line_no = _find_misplaced_module_use_server_directive(content)
        if line_no is None:
            return None
        return {"file": filepath, "line": line_no}

    return scan_candidate_files(path, probe=probe)


def scan_nextjs_use_client_not_first(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules where 'use client' exists but is not the first meaningful line."""
    if not info.uses_app_router:
        return [], 0

    def accept(filepath: str) -> bool:
        return _is_under_any_root(filepath, info.app_roots)

    def probe(filepath: str, content: str) -> dict | None:
        if _has_use_client_directive(content):
            return None
        line_no = _find_use_client_directive_anywhere(content)
        if line_no is None:
            return None
        return {"file": filepath, "line": line_no}

    return scan_candidate_files(path, accept=accept, probe=probe)


def _is_browser_global_candidate(filepath: str, info: NextjsFrameworkInfo) -> bool:
    if not _is_under_any_root(filepath, info.app_roots):
        return False
    if filepath.endswith(("/route.ts", "/route.tsx")):
        return False
    return not _is_test_or_story_file(filepath)


def _browser_global_entry(filepath: str, content: str) -> dict | None:
    if _has_use_client_directive(content):
        return None
    code = _code_text(_strip_ts_comments(content))
    match = _BROWSER_GLOBAL_ACCESS_RE.search(code)
    if not match:
        return None
    return {
        "file": filepath,
        "line": line_for(code, match.start()),
        "global": match.group("global"),
    }


def scan_nextjs_browser_globals_missing_use_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules using browser globals without a 'use client' directive."""
    if not info.uses_app_router:
        return [], 0

    def accept(filepath: str) -> bool:
        return _is_browser_global_candidate(filepath, info)

    return scan_candidate_files(
        path, accept=accept, probe=_browser_global_entry
    )


def scan_nextjs_client_layouts(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router layout modules that are marked as client components."""
    if not info.uses_app_router:
        return [], 0

    def accept(filepath: str) -> bool:
        return _is_under_any_root(filepath, info.app_roots) and _is_layout_module(
            filepath
        )

    def probe(filepath: str, content: str) -> dict | None:
        if not _has_use_client_directive(content):
            return None
        return {"file": filepath, "line": 1}

    return scan_candidate_files(path, accept=accept, probe=probe)


def scan_nextjs_async_client_components(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules exporting async default components (invalid in Next.js)."""
    if not info.uses_app_router:
        return [], 0

    def probe(filepath: str, content: str) -> dict | None:
        if not _has_use_client_directive(content):
            return None
        code = _code_text(_strip_ts_comments(content))
        match = _ASYNC_EXPORT_DEFAULT_RE.search(code)
        if not match:
            return None
        return {"file": filepath, "line": line_for(code, match.start())}

    return scan_candidate_files(path, probe=probe)


def scan_nextjs_use_server_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules that include a 'use server' directive."""
    if not info.uses_app_router:
        return [], 0

    def probe(filepath: str, content: str) -> dict | None:
        if not _has_use_client_directive(content):
            return None
        line_no = _find_misplaced_module_use_server_directive(content)
        if line_no is None:
            return None
        return {"file": filepath, "line": line_no}

    return scan_candidate_files(path, probe=probe)


def _hook_call_entry(filepath: str, content: str) -> dict | None:
    code = _code_text(content)
    match = _CLIENT_HOOK_CALL_RE.search(code) or _REACT_NAMESPACE_HOOK_CALL_RE.search(
        code
    )
    if not match:
        return None
    hook = match.group(0).split("(")[0].strip()
    return {"file": filepath, "line": line_for(code, match.start()), "hook": hook}


def scan_rsc_missing_use_client(path: Path, info: NextjsFrameworkInfo) -> tuple[list[dict], int]:
    """Find App Router modules that appear to use client-only React hooks without 'use client'."""
    if not info.uses_app_router:
        return [], 0

    def accept(filepath: str) -> bool:
        return _is_under_any_root(
            filepath, info.app_roots
        ) and not _is_test_or_story_file(filepath)

    def probe(filepath: str, content: str) -> dict | None:
        if _has_use_client_directive(content):
            return None
        if _find_use_client_directive_anywhere(content) is not None:
            return None
        return _hook_call_entry(filepath, content)

    return scan_candidate_files(path, accept=accept, probe=probe)


def scan_nextjs_navigation_hooks_missing_use_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules using next/navigation hooks without 'use client'."""
    if not info.uses_app_router:
        return [], 0

    def accept(filepath: str) -> bool:
        return _is_under_any_root(
            filepath, info.app_roots
        ) and not _is_test_or_story_file(filepath)

    def probe(filepath: str, content: str) -> dict | None:
        if _has_use_client_directive(content):
            return None
        if _find_use_client_directive_anywhere(content) is not None:
            return None
        code = _code_text(_strip_ts_comments(content))
        match = _NEXT_NAV_HOOK_CALL_RE.search(code)
        if not match:
            return None
        hook = match.group(0).split("(")[0].strip()
        return {"file": filepath, "line": line_for(code, match.start()), "hook": hook}

    return scan_candidate_files(path, accept=accept, probe=probe)


def _process_env_occurrences(
    code: str, pattern: re.Pattern[str]
) -> list[tuple[str, int]]:
    return [
        (match.group(1), line_for(code, match.start()))
        for match in pattern.finditer(code)
    ]


def _process_env_references(code: str) -> list[tuple[str, int]]:
    return _process_env_occurrences(
        code, _PROCESS_ENV_DOT_RE
    ) + _process_env_occurrences(code, _PROCESS_ENV_BRACKET_RE)


def _is_client_env_leak_name(name: str) -> bool:
    return not name.startswith("NEXT_PUBLIC_") and name not in _CLIENT_ENV_ALLOWLIST


def _env_leak_entry(filepath: str, content: str) -> dict | None:
    if not _has_use_client_directive(content):
        return None
    code = _code_text(_strip_ts_comments(content))
    bad_occurrences = [
        (name, line_no)
        for name, line_no in _process_env_references(code)
        if _is_client_env_leak_name(name)
    ]
    if not bad_occurrences:
        return None
    bad_vars = sorted({name for name, _ in bad_occurrences})
    first_line = min(line_no for _, line_no in bad_occurrences)
    return {"file": filepath, "line": first_line, "vars": bad_vars}


def scan_nextjs_env_leaks_in_client(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find 'use client' modules that reference non-NEXT_PUBLIC_* env vars via process.env."""
    if not info.uses_app_router:
        return [], 0
    return scan_candidate_files(path, probe=_env_leak_entry)
