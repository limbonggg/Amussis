"""Next.js App Router scanners: app-tree artifacts, legacy imports, route handlers, middleware."""

from __future__ import annotations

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
from .scanners_runner import line_for, scan_candidate_files, scan_router_files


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

_ROUTE_HANDLER_NAMES = {"route.ts", "route.tsx", "route.js", "route.jsx"}
_MIDDLEWARE_PATHS = {
    "middleware.ts",
    "middleware.tsx",
    "middleware.js",
    "middleware.jsx",
    "src/middleware.ts",
    "src/middleware.tsx",
    "src/middleware.js",
    "src/middleware.jsx",
}


def _pages_router_api_matches(code: str) -> list[dict]:
    matches: list[dict] = []
    for m in _NEXTJS_PAGES_ROUTER_API_RE.finditer(code):
        name = m.group("fn") or m.group("const") or m.group("assign") or ""
        if not name:
            continue
        matches.append({"name": name, "line": line_for(code, m.start())})
    return matches


def _is_route_handler_file(filepath: str, app_roots: tuple[str, ...]) -> bool:
    if not _is_under_any_root(filepath, app_roots):
        return False
    return filepath.endswith(("/route.ts", "/route.tsx", "/route.js", "/route.jsx")) or filepath in _ROUTE_HANDLER_NAMES


def _is_middleware_file(
    filepath: str,
    package_root: Path | tuple[Path, ...],
) -> bool:
    root = get_project_root().resolve()
    candidate = Path(filepath)
    if not candidate.is_absolute():
        candidate = root / candidate
    package_roots = (
        package_root if isinstance(package_root, tuple) else (package_root,)
    )
    resolved_candidate = candidate.resolve()
    for package_root_item in package_roots:
        try:
            package_relative = resolved_candidate.relative_to(
                package_root_item.resolve()
            ).as_posix()
        except ValueError:
            continue
        if package_relative in _MIDDLEWARE_PATHS:
            return True
    return False


def _route_handler_base_findings(content: str, search_text: str, code_text: str) -> list[dict]:
    findings: list[dict] = []
    if _has_use_client_directive(content):
        findings.append({"kind": "use_client", "line": 1})
    react_import = re.search(
        r"""(?:from\s+['"]react['"]|require\(\s*['"]react['"]\s*\))""",
        search_text,
    )
    if react_import:
        findings.append({"kind": "react_import", "line": line_for(search_text, react_import.start())})
    hook_call = _CLIENT_HOOK_CALL_RE.search(code_text) or _REACT_NAMESPACE_HOOK_CALL_RE.search(code_text)
    if hook_call:
        findings.append({"kind": "react_hook_call", "line": line_for(search_text, hook_call.start())})
    nav_import = _NEXT_NAV_IMPORT_RE.search(search_text)
    if nav_import:
        findings.append({"kind": "next_navigation_import", "line": line_for(search_text, nav_import.start())})
    return findings


def _route_handler_api_findings(code_text: str) -> list[dict]:
    findings: list[dict] = []
    checks = (
        (_EXPORT_DEFAULT_RE, "default_export"),
        (_NEXTAPI_TYPES_RE, "next_api_types"),
        (_RES_STATUS_RE, "res_status_usage"),
    )
    for regex, kind in checks:
        match = regex.search(code_text)
        if match:
            findings.append({"kind": kind, "line": line_for(code_text, match.start())})
    return findings


def _invalid_route_import_findings(imports: list[dict]) -> list[dict]:
    findings: list[dict] = []
    for imp in imports:
        module = imp["module"]
        if module in _INVALID_REACTY_MODULES_IN_ROUTE_CONTEXT:
            findings.append({"kind": f"invalid_import::{module}", "line": imp["line"]})
    return findings


def _node_builtin_findings(imports: list[dict], *, prefix: str) -> list[dict]:
    findings: list[dict] = []
    for imp in imports:
        module = imp["module"]
        if _is_node_builtin(module):
            findings.append({"kind": f"{prefix}::{module}", "line": imp["line"]})
    return findings


def _route_handler_import_findings(
    imports: list[dict],
    search_text: str,
    *,
    is_middleware: bool,
    is_route_handler: bool,
) -> list[dict]:
    findings = _invalid_route_import_findings(imports)
    if is_middleware:
        findings.extend(_node_builtin_findings(imports, prefix="node_builtin_import"))
    elif is_route_handler and _RUNTIME_EDGE_RE.search(search_text):
        findings.extend(_node_builtin_findings(imports, prefix="edge_runtime_node_builtin_import"))
    return findings


def _scan_route_handler_file(
    filepath: str,
    content: str,
    *,
    is_route_handler: bool,
    is_middleware: bool,
) -> list[dict]:
    search_text = _strip_ts_comments(content)
    code_text = _code_text(search_text)
    imports = _iter_import_specifiers(search_text)
    findings = _route_handler_base_findings(content, search_text, code_text)
    if is_route_handler:
        findings.extend(_route_handler_api_findings(code_text))
    findings.extend(
        _route_handler_import_findings(
            imports,
            search_text,
            is_middleware=is_middleware,
            is_route_handler=is_route_handler,
        )
    )
    if filepath.endswith(".tsx"):
        jsx_return = re.search(r"""\breturn\s*<""", code_text)
        if jsx_return:
            findings.append({"kind": "jsx_return", "line": line_for(code_text, jsx_return.start())})
    return findings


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


def _next_head_entry(filepath: str, content: str) -> dict | None:
    search_text = _strip_ts_comments(content)
    for imp in _iter_import_specifiers(search_text):
        if imp["module"] == "next/head":
            return {"file": filepath, "line": imp["line"]}
    return None


def scan_nextjs_next_head_in_app_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router modules importing legacy next/head."""
    return scan_router_files(path, info, router="app", probe=_next_head_entry)


def _next_router_import_entry(filepath: str, content: str) -> dict | None:
    search_text = _strip_ts_comments(content)
    match = _NEXT_ROUTER_IMPORT_RE.search(search_text)
    if not match:
        return None
    return {"file": filepath, "line": line_for(search_text, match.start())}


def scan_next_router_imports_in_app_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find App Router files importing legacy `next/router`."""
    return scan_router_files(
        path, info, router="app", probe=_next_router_import_entry
    )


def _pages_router_api_entry(filepath: str, content: str) -> dict | None:
    code = _code_text(_strip_ts_comments(content))
    matches = _pages_router_api_matches(code)
    if not matches:
        return None
    return {
        "file": filepath,
        "line": matches[0]["line"],
        "apis": matches,
        "names": sorted({mm["name"] for mm in matches}),
    }


def scan_nextjs_pages_router_apis_in_app_router(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Find Pages Router data fetching APIs used under the App Router tree."""
    return scan_router_files(
        path, info, router="app", probe=_pages_router_api_entry
    )


def _route_handler_entry(
    filepath: str,
    content: str,
    app_roots: tuple[str, ...],
    package_root: Path | tuple[Path, ...],
) -> dict | None:
    is_route_handler = _is_route_handler_file(filepath, app_roots)
    is_middleware = _is_middleware_file(filepath, package_root)
    findings = _scan_route_handler_file(
        filepath,
        content,
        is_route_handler=is_route_handler,
        is_middleware=is_middleware,
    )
    if not findings:
        return None
    kind = "route_handler" if is_route_handler else "middleware"
    return {
        "file": filepath,
        "line": findings[0]["line"],
        "kind": kind,
        "reason": ", ".join(str(finding.get("kind", "misuse")) for finding in findings),
        "findings": findings,
    }


def scan_nextjs_route_handlers_and_middleware_misuse(
    path: Path, info: NextjsFrameworkInfo
) -> tuple[list[dict], int]:
    """Special-case checks for `app/**/route.ts(x)` and `middleware.ts`."""
    if not info.uses_app_router:
        return [], 0
    return scan_candidate_files(
        path,
        accept=lambda filepath: _is_route_handler_file(filepath, info.app_roots)
        or _is_middleware_file(filepath, info.resolved_package_roots),
        probe=lambda filepath, content: _route_handler_entry(
            filepath, content, info.app_roots, info.resolved_package_roots
        ),
    )
