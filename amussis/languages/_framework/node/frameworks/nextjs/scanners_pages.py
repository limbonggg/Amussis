"""Next.js Pages Router scanners: pages-tree integrity and App Router leakage."""

from __future__ import annotations

from pathlib import Path

from amussis.languages._framework.node.js_text import (
    code_text as _code_text,
    strip_js_ts_comments as _strip_ts_comments,
)

from .info import NextjsFrameworkInfo
from .scanners_common import (
    _NEXTJS_SERVER_ONLY_IMPORTS,
    _ROUTE_HANDLER_HTTP_EXPORT_RE,
    _is_under_any_root,
    _iter_import_specifiers,
)
from .scanners_runner import (
    imports_entry,
    line_for,
    scan_candidate_files,
    scan_router_files,
    server_export_entry,
)


def _is_pages_document_module(filepath: str) -> bool:
    name = Path(filepath).name
    return name.startswith("_document.")


def _is_allowed_next_document(filepath: str, info: NextjsFrameworkInfo) -> bool:
    return (
        info.uses_pages_router
        and _is_under_any_root(filepath, info.pages_roots)
        and _is_pages_document_module(filepath)
    )


def _is_pages_api_route(filepath: str, pages_roots: tuple[str, ...]) -> bool:
    return any(
        filepath.startswith(root.rstrip("/") + "/api/")
        or filepath == (root.rstrip("/") + "/api")
        for root in pages_roots
    )


def _bad_next_document_lines(
    filepath: str,
    search_text: str,
    info: NextjsFrameworkInfo,
) -> list[int]:
    if _is_allowed_next_document(filepath, info):
        return []
    return [
        imp["line"]
        for imp in _iter_import_specifiers(search_text)
        if imp["module"] == "next/document"
    ]


def _next_document_misuse_entry(
    filepath: str, content: str, info: NextjsFrameworkInfo
) -> dict | None:
    search_text = _strip_ts_comments(content)
    bad_lines = _bad_next_document_lines(filepath, search_text, info)
    if not bad_lines:
        return None
    return {"file": filepath, "line": min(bad_lines)}


def scan_nextjs_next_document_misuse(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find next/document imports outside Pages Router `_document.*`."""

    def probe(filepath: str, content: str) -> dict | None:
        return _next_document_misuse_entry(filepath, content, info)

    return scan_candidate_files(path, probe=probe)


def _server_module_in_pages_entry(filepath: str, content: str) -> dict | None:
    search_text = _strip_ts_comments(content)
    imports = _iter_import_specifiers(search_text)
    bad = [imp for imp in imports if imp["module"] in _NEXTJS_SERVER_ONLY_IMPORTS]
    return imports_entry(filepath, bad)


def scan_nextjs_server_modules_in_pages_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router modules importing App Router server-only Next.js modules."""
    return scan_router_files(
        path,
        info,
        router="pages",
        probe=_server_module_in_pages_entry,
        accept=lambda filepath: not _is_pages_api_route(
            filepath, info.pages_roots
        ),
    )


def _pages_api_route_handler_entry(filepath: str, content: str) -> dict | None:
    search_text = _strip_ts_comments(content)
    code = _code_text(search_text)
    match = _ROUTE_HANDLER_HTTP_EXPORT_RE.search(code)
    if not match:
        return None
    return {
        "file": filepath,
        "line": line_for(code, match.start()),
        "method": match.group(1),
    }


def scan_nextjs_pages_api_route_handlers(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router API routes using App Router route handler patterns (export GET/POST/etc)."""
    return scan_router_files(
        path,
        info,
        router="pages",
        probe=_pages_api_route_handler_entry,
        accept=lambda filepath: _is_pages_api_route(
            filepath, info.pages_roots
        ),
    )


def scan_nextjs_app_router_exports_in_pages_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router modules exporting App Router metadata/config exports."""
    return scan_router_files(
        path, info, router="pages", probe=server_export_entry
    )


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
