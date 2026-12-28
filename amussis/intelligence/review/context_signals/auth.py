"""Authorization and RLS signals for review context."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from amussis.base.discovery.file_paths import is_server_only_path
from amussis.languages.framework import (
    AUTH_GUARD_TOKEN_RE,
    AUTH_LOOKUP_TOKEN_RE,
    SERVICE_ROLE_TOKEN_RE,
)

_ROUTE_AUTH_RE = re.compile(
    r"@(?:app|router|api)\.(?:get|post|put|patch|delete|route)\b"
    r"|app\.(?:get|post|put|patch|delete)\("
    r"|export\s+(?:async\s+)?function\s+(?:GET|POST|PUT|PATCH|DELETE)\b"
    r"|@router\.(?:get|post|put|patch|delete)\b",
    re.MULTILINE,
)
_AUTH_GUARD_RE = AUTH_GUARD_TOKEN_RE
_AUTH_LOOKUP_RE = AUTH_LOOKUP_TOKEN_RE
_AUTH_USAGE_RE = re.compile(
    r"\buseAuth\b|\bgetServerSession\b|\brequest\.user\b|\bsession\.user\b|\bgetUser\b"
    r"|\bauth\.getUser\b|\bsupabase\.auth(?:\.getUser)?\b"
)
_AUTH_DENIAL_RE = re.compile(
    r"\b(?:401|403|unauthori[sz]ed|forbidden)\b"
    r"|NextResponse\.redirect\b|\bredirect\s*\("
    r"|new\s+Response\s*\([^)]*status\s*:\s*(?:401|403)"
    r"|abort\s*\(\s*(?:401|403)"
    r"|HTTPException\s*\([^)]*status_code\s*=\s*(?:401|403)",
    re.IGNORECASE,
)
_NEGATED_AUTH_BRANCH_RE = re.compile(
    r"\bif\s*\(\s*!\s*[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?\s*\)"
    r"|\bif\s+not\s+[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?",
    re.IGNORECASE,
)
_PUBLIC_ROUTE_RE = re.compile(
    r"\b(?:allow_anonymous|allowanonymous|permit_all|public[_\s-]?route|public_endpoint)\b|@\s*public\b",
    re.IGNORECASE,
)
_AUTH_SOURCE_EXTENSIONS = frozenset(
    {
        ".c",
        ".cc",
        ".cpp",
        ".cs",
        ".go",
        ".java",
        ".js",
        ".jsx",
        ".kt",
        ".mjs",
        ".php",
        ".py",
        ".rb",
        ".rs",
        ".sql",
        ".swift",
        ".ts",
        ".tsx",
    }
)
_NON_RUNTIME_AUTH_SEGMENTS = frozenset(
    {
        "doc",
        "docs",
        "example",
        "examples",
        "guide",
        "guidance",
        "prompt",
        "prompts",
        "template",
        "templates",
    }
)
_NON_RUNTIME_AUTH_BASENAMES = (
    "agents",
    "prompt",
    "prompts",
    "query",
    "readme",
)
_SQL_IDENT = r'(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|\w+)'
_SCHEMA_QUALIFIED_IDENT = rf"(?:{_SQL_IDENT}\.)?({_SQL_IDENT})"
_RLS_TABLE_RE = re.compile(
    rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{_SCHEMA_QUALIFIED_IDENT}",
    re.IGNORECASE,
)
_RLS_ENABLE_RE = re.compile(
    rf"ALTER\s+TABLE\s+{_SCHEMA_QUALIFIED_IDENT}\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY",
    re.IGNORECASE,
)
_RLS_POLICY_RE = re.compile(
    rf"CREATE\s+POLICY\s+{_SQL_IDENT}\s+ON\s+{_SCHEMA_QUALIFIED_IDENT}",
    re.IGNORECASE,
)
_SUPABASE_CLIENT_RE = re.compile(r"\bcreateClient\b")
# Row-Level Security is Postgres-family technology (the enable/policy syntax
# above is literally Postgres). Tables in a corpus with no Postgres affinity
# -- SQLite, flat files, anything else -- cannot carry RLS, so flagging them
# as "without RLS" fabricates a violation class the project does not have.
# Affinity self-evidences when existing Postgres RLS syntax or any
# Postgres-family driver/client marker appears in the scanned corpus.
_POSTGRES_AFFINITY_RE = re.compile(
    r"(?:\bpostgres(?:ql)?\b|\bpsycopg2?\b|\basyncpg\b|\bpg8000\b|\bPgPool(?:Options)?\b|\bPgConnection\b|\bcreateClient\b"
    r"|ENABLE\s+ROW\s+LEVEL\s+SECURITY|CREATE\s+POLICY)",
    re.IGNORECASE,
)


_SQL_IDENT_WRAPPERS = (('"', '"'), ("`", "`"), ("[", "]"))


def _normalize_sql_ident(raw: str) -> str:
    """Strip surrounding quotes/brackets from a SQL identifier for comparison."""
    if len(raw) >= 2:
        for opener, closer in _SQL_IDENT_WRAPPERS:
            if raw[0] == opener and raw[-1] == closer:
                return raw[1:-1]
    return raw


@dataclass(frozen=True)
class RouteAuthCoverage:
    handlers: int
    with_auth: int
    without_auth: int
    public_routes: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "handlers": self.handlers,
            "with_auth": self.with_auth,
            "without_auth": self.without_auth,
            "public_routes": self.public_routes,
        }


@dataclass(frozen=True)
class AuthorizationSignals:
    """Canonical authorization-signal payload shared by review context paths."""

    route_auth_coverage: dict[str, RouteAuthCoverage] = field(default_factory=dict)
    rls_with: list[str] = field(default_factory=list)
    rls_without: list[str] = field(default_factory=list)
    rls_policy_only: list[str] = field(default_factory=list)
    rls_files: dict[str, list[str]] = field(default_factory=dict)
    service_role_usage: list[str] = field(default_factory=list)
    auth_patterns: dict[str, int] = field(default_factory=dict)
    auth_guard_patterns: dict[str, int] = field(default_factory=dict)
    auth_usage_patterns: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {}
        if self.route_auth_coverage:
            payload["route_auth_coverage"] = {
                path: coverage.as_dict()
                for path, coverage in sorted(self.route_auth_coverage.items())
            }
        if self.rls_with or self.rls_without or self.rls_policy_only:
            rls_payload: dict[str, object] = {
                "with_rls": self.rls_with,
                "without_rls": self.rls_without,
            }
            if self.rls_policy_only:
                rls_payload["policy_only"] = self.rls_policy_only
            if self.rls_files:
                rls_payload["files"] = self.rls_files
            payload["rls_coverage"] = rls_payload
        if self.service_role_usage:
            payload["service_role_usage"] = self.service_role_usage
        if self.auth_patterns:
            payload["auth_patterns"] = self.auth_patterns
        if self.auth_guard_patterns:
            payload["auth_guard_patterns"] = self.auth_guard_patterns
        if self.auth_usage_patterns:
            payload["auth_usage_patterns"] = self.auth_usage_patterns
        return payload


@dataclass
class _AuthScanState:
    route_auth: dict[str, RouteAuthCoverage] = field(default_factory=dict)
    rls_tables: set[str] = field(default_factory=set)
    rls_enabled: set[str] = field(default_factory=set)
    rls_policy_tables: set[str] = field(default_factory=set)
    rls_table_files: dict[str, list[str]] = field(default_factory=dict)
    rls_policy_files: dict[str, list[str]] = field(default_factory=dict)
    service_role_files: set[str] = field(default_factory=set)
    auth_patterns: dict[str, int] = field(default_factory=dict)
    auth_guard_patterns: dict[str, int] = field(default_factory=dict)
    auth_usage_patterns: dict[str, int] = field(default_factory=dict)


def _scan_route_auth(content: str) -> RouteAuthCoverage | None:
    route_segments = _route_segments(content)
    if not route_segments:
        return None
    handler_count = len(route_segments)
    auth_count = 0
    public_count = 0
    for segment in route_segments:
        if _segment_has_auth_enforcement(segment):
            auth_count += 1
        elif _PUBLIC_ROUTE_RE.search(segment):
            public_count += 1
    return RouteAuthCoverage(
        handlers=handler_count,
        with_auth=auth_count,
        without_auth=max(0, handler_count - auth_count - public_count),
        public_routes=public_count,
    )


def _scan_rls_content(content: str, rpath: str, state: _AuthScanState) -> None:
    for match in _RLS_TABLE_RE.finditer(content):
        table = _normalize_sql_ident(match.group(1))
        state.rls_tables.add(table)
        state.rls_table_files.setdefault(table, []).append(rpath)
    for match in _RLS_ENABLE_RE.finditer(content):
        table = match.group(1)
        if table:
            state.rls_enabled.add(_normalize_sql_ident(table))
    for match in _RLS_POLICY_RE.finditer(content):
        table = match.group(1)
        if table:
            normalized_table = _normalize_sql_ident(table)
            state.rls_policy_tables.add(normalized_table)
            state.rls_policy_files.setdefault(normalized_table, []).append(rpath)


def _is_service_role_usage(filepath: str, content: str) -> bool:
    return bool(
        SERVICE_ROLE_TOKEN_RE.search(content)
        and _SUPABASE_CLIENT_RE.search(content)
        and not is_server_only_path(filepath)
    )


def _record_auth_patterns(content: str, rpath: str, state: _AuthScanState) -> None:
    guard_count = len(_AUTH_GUARD_RE.findall(content))
    usage_count = len(_AUTH_USAGE_RE.findall(content))
    if guard_count > 0:
        state.auth_guard_patterns[rpath] = guard_count
    if usage_count > 0:
        state.auth_usage_patterns[rpath] = usage_count
    total_auth_signals = guard_count + usage_count
    if total_auth_signals > 0:
        state.auth_patterns[rpath] = total_auth_signals


def _scan_auth_source_file(
    filepath: str,
    content: str,
    rel_fn: Callable[[str], str],
    state: _AuthScanState,
) -> None:
    rpath = rel_fn(filepath)
    coverage = _scan_route_auth(content)
    if coverage is not None:
        state.route_auth[rpath] = coverage
    _scan_rls_content(content, rpath, state)
    if _is_service_role_usage(filepath, content):
        state.service_role_files.add(rpath)
    _record_auth_patterns(content, rpath, state)


def _rls_files_by_table(
    tables_without_rls: set[str], state: _AuthScanState
) -> dict[str, list[str]]:
    return {
        table: sorted(
            {
                *state.rls_table_files.get(table, []),
                *state.rls_policy_files.get(table, []),
            }
        )
        for table in sorted(tables_without_rls)
        if table in state.rls_table_files or table in state.rls_policy_files
    }


def gather_auth_context(
    file_contents: dict[str, str],
    *,
    rel_fn: Callable[[str], str],
) -> dict[str, object]:
    """Compute auth/RLS context from file contents.

    Returns route auth coverage, RLS coverage, service role usage, and auth patterns.
    """
    state = _AuthScanState()
    # Affinity evidence counts from ANY scanned file, not only auth-source
    # files: a driver import typically lives in a db/pool module that has no
    # auth markers of its own.
    postgres_affinity = any(
        _POSTGRES_AFFINITY_RE.search(content) for content in file_contents.values()
    )
    for filepath, content in file_contents.items():
        if not _is_auth_source_file(filepath):
            continue
        _scan_auth_source_file(filepath, content, rel_fn, state)

    # No Postgres-family evidence anywhere in the scanned corpus: RLS is
    # not a concept the project's storage can express, so absence of it
    # is not a finding. Honest silence beats fabricated violations.
    rls_tables = state.rls_tables if postgres_affinity else set()
    tables_without_rls = rls_tables - state.rls_enabled
    return AuthorizationSignals(
        route_auth_coverage=state.route_auth,
        rls_with=sorted(rls_tables & state.rls_enabled),
        rls_without=sorted(tables_without_rls),
        rls_policy_only=sorted(
            (state.rls_policy_tables & rls_tables) - state.rls_enabled
        ),
        rls_files=_rls_files_by_table(tables_without_rls, state),
        service_role_usage=sorted(state.service_role_files),
        auth_patterns=state.auth_patterns,
        auth_guard_patterns=state.auth_guard_patterns,
        auth_usage_patterns=state.auth_usage_patterns,
    ).as_dict()


def _route_segments(content: str) -> list[str]:
    """Split source into route-handler scoped segments."""
    matches = list(_ROUTE_AUTH_RE.finditer(content))
    if not matches:
        return []
    segments: list[str] = []
    for idx, match in enumerate(matches):
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        segments.append(content[start:end])
    return segments


def _segment_has_auth_enforcement(segment: str) -> bool:
    """Return True when a route segment contains an actual auth guard, not just lookup."""
    if _AUTH_GUARD_RE.search(segment):
        return True
    if not _AUTH_LOOKUP_RE.search(segment):
        return False
    return bool(_NEGATED_AUTH_BRANCH_RE.search(segment) and _AUTH_DENIAL_RE.search(segment))


def is_auth_runtime_path(filepath: str) -> bool:
    """Return True when a path looks like executable auth-bearing source."""
    lower = filepath.lower().replace("\\", "/")
    if not any(lower.endswith(ext) for ext in _AUTH_SOURCE_EXTENSIONS):
        return False
    parts = [part for part in lower.split("/") if part]
    if any(part in _NON_RUNTIME_AUTH_SEGMENTS for part in parts[:-1]):
        return False
    basename = parts[-1] if parts else lower
    stem, _, _ext = basename.partition(".")
    if stem in _NON_RUNTIME_AUTH_BASENAMES:
        return False
    return True


def _is_auth_source_file(filepath: str) -> bool:
    """Backward-compatible wrapper for auth runtime-path filtering."""
    return is_auth_runtime_path(filepath)


__all__ = [
    "AuthorizationSignals",
    "RouteAuthCoverage",
    "gather_auth_context",
    "is_auth_runtime_path",
]
