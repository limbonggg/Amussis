"""Next.js App Router scanners: app-tree artifacts, legacy imports, route handlers, middleware."""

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
    _CLIENT_HOOK_CALL_RE, _NEXT_NAV_IMPORT_RE, _REACT_NAMESPACE_HOOK_CALL_RE,
    _has_use_client_directive, _is_node_builtin, _is_under_any_root,
    _iter_import_specifiers
)

logger = logging.getLogger(__name__)


_NEXT_ROUTER_IMPORT_RE = re.compile(
    r"""(?:from\s+['"]next/router['"]|require\(\s*['"]next/router['"]\s*\))"""
)


_NEXTJS_PAGES_ROUTER_API_RE = re.compile(
    r"""\b(?:export\s+(?:async\s+)?function\s+(?P<fn>getServerSideProps|getStaticProps|getStaticPaths|getInitialProps)\b|export\s+const\s+(?P<const>getServerSideProps|getStaticProps|getStaticPaths|getInitialProps)\b|\b(?P<assign>getServerSideProps|getStaticProps|getStaticPaths|getInitialProps)\s*=)"""
)


_INVALID_REACTY_MODULES_IN_ROUTE_CONTEXT: set[str] = {
    "next/link",
    "next/image",
    "next/head",
    "next/script",
}


_EXPORT_DEFAULT_RE = re.compile(r"""\bexport\s+default\b""")


_NEXTAPI_TYPES_RE = re.compile(r"""\bNextApi(?:Request|Response)\b""")


_RES_STATUS_RE = re.compile(r"""\bres\.status\s*\(""")


_RUNTIME_EDGE_RE = re.compile(r"""\bexport\s+const\s+runtime\s*=\s*['"]edge['"]""")


def scan_nextjs_pages_router_artifacts_in_app_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router artifact filenames (e.g. _app.tsx) under app/ trees."""
    if not info.uses_app_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0
    for filepath in find_js_ts_and_tsx_files(path):
        if not _is_under_any_root(filepath, info.app_roots):
            continue

        scanned += 1
        name = Path(filepath).name
        if not (name.startswith("_app.") or name.startswith("_document.") or name.startswith("_error.")):
            continue

        entries.append({"file": filepath, "line": 1, "name": name})

    return entries, scanned


def scan_nextjs_next_head_in_app_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules importing legacy next/head."""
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

        search_text = _strip_ts_comments(content)
        for imp in _iter_import_specifiers(search_text):
            if imp["module"] == "next/head":
                entries.append({"file": filepath, "line": imp["line"]})
                break

    return entries, scanned


def scan_next_router_imports_in_app_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router files importing legacy `next/router`."""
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

        search_text = _strip_ts_comments(content)
        match = _NEXT_ROUTER_IMPORT_RE.search(search_text)
        if not match:
            continue

        line_no = search_text[: match.start()].count("\n") + 1
        entries.append({"file": filepath, "line": line_no})

    return entries, scanned


def scan_nextjs_pages_router_apis_in_app_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router data fetching APIs used under the App Router tree."""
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

        code = _code_text(_strip_ts_comments(content))
        matches: list[dict] = []
        for m in _NEXTJS_PAGES_ROUTER_API_RE.finditer(code):
            name = m.group("fn") or m.group("const") or m.group("assign") or ""
            if not name:
                continue
            line_no = code[: m.start()].count("\n") + 1
            matches.append({"name": name, "line": line_no})

        if not matches:
            continue

        entries.append(
            {
                "file": filepath,
                "line": matches[0]["line"],
                "apis": matches,
                "names": sorted({mm["name"] for mm in matches}),
            }
        )

    return entries, scanned


def scan_nextjs_route_handlers_and_middleware_misuse(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Special-case checks for `app/**/route.ts(x)` and `middleware.ts`."""
    if not info.uses_app_router:
        return [], 0

    entries: list[dict] = []
    scanned = 0

    def _is_route_handler(fp: str) -> bool:
        if not _is_under_any_root(fp, info.app_roots):
            return False
        return fp.endswith(("/route.ts", "/route.tsx", "/route.js", "/route.jsx")) or fp in {
            "route.ts",
            "route.tsx",
            "route.js",
            "route.jsx",
        }

    def _is_middleware(fp: str) -> bool:
        return fp in {
            "middleware.ts",
            "middleware.tsx",
            "middleware.js",
            "middleware.jsx",
            "src/middleware.ts",
            "src/middleware.tsx",
            "src/middleware.js",
            "src/middleware.jsx",
        }

    for filepath in find_js_ts_and_tsx_files(path):
        if not (_is_route_handler(filepath) or _is_middleware(filepath)):
            continue

        scanned += 1
        try:
            full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = full.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable Next.js candidate %s: %s", filepath, exc)
            continue

        search_text = _strip_ts_comments(content)
        code_text = _code_text(search_text)
        findings: list[dict] = []

        if _has_use_client_directive(content):
            findings.append({"kind": "use_client", "line": 1})

        react_import = re.search(
            r"""(?:from\s+['"]react['"]|require\(\s*['"]react['"]\s*\))""",
            search_text,
        )
        if react_import:
            findings.append(
                {
                    "kind": "react_import",
                    "line": search_text[: react_import.start()].count("\n") + 1,
                }
            )

        hook_call = _CLIENT_HOOK_CALL_RE.search(code_text) or _REACT_NAMESPACE_HOOK_CALL_RE.search(code_text)
        if hook_call:
            findings.append(
                {
                    "kind": "react_hook_call",
                    "line": search_text[: hook_call.start()].count("\n") + 1,
                }
            )

        nav_import = _NEXT_NAV_IMPORT_RE.search(search_text)
        if nav_import:
            findings.append(
                {
                    "kind": "next_navigation_import",
                    "line": search_text[: nav_import.start()].count("\n") + 1,
                }
            )

        if _is_route_handler(filepath):
            default_export = _EXPORT_DEFAULT_RE.search(code_text)
            if default_export:
                findings.append(
                    {
                        "kind": "default_export",
                        "line": code_text[: default_export.start()].count("\n") + 1,
                    }
                )

            nextapi = _NEXTAPI_TYPES_RE.search(code_text)
            if nextapi:
                findings.append(
                    {
                        "kind": "next_api_types",
                        "line": code_text[: nextapi.start()].count("\n") + 1,
                    }
                )

            res_status = _RES_STATUS_RE.search(code_text)
            if res_status:
                findings.append(
                    {
                        "kind": "res_status_usage",
                        "line": code_text[: res_status.start()].count("\n") + 1,
                    }
                )

        imports = _iter_import_specifiers(search_text)
        for imp in imports:
            module = imp["module"]
            if module in _INVALID_REACTY_MODULES_IN_ROUTE_CONTEXT:
                findings.append({"kind": f"invalid_import::{module}", "line": imp["line"]})

        if _is_middleware(filepath):
            for imp in imports:
                module = imp["module"]
                if _is_node_builtin(module):
                    findings.append({"kind": f"node_builtin_import::{module}", "line": imp["line"]})
        elif _is_route_handler(filepath):
            runtime_edge = _RUNTIME_EDGE_RE.search(code_text)
            if runtime_edge:
                for imp in imports:
                    module = imp["module"]
                    if _is_node_builtin(module):
                        findings.append(
                            {"kind": f"edge_runtime_node_builtin_import::{module}", "line": imp["line"]}
                        )

        if filepath.endswith(".tsx"):
            jsx_return = re.search(r"""\breturn\s*<""", code_text)
            if jsx_return:
                findings.append(
                    {
                        "kind": "jsx_return",
                        "line": code_text[: jsx_return.start()].count("\n") + 1,
                    }
                )

        if not findings:
            continue

        kind = "route_handler" if _is_route_handler(filepath) else "middleware"
        entries.append(
            {"file": filepath, "line": findings[0]["line"], "kind": kind, "findings": findings}
        )

    return entries, scanned
