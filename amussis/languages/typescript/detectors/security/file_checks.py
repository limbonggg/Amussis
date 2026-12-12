"""File-level TypeScript/SQL security checks."""

from __future__ import annotations

import re
from collections import defaultdict

from amussis.languages.typescript.detectors.security.auth_scope import (
    _blank_nested_function_bodies,
    _has_auth_enforcement,
    _matching_brace,
)
from amussis.languages.typescript.detectors.security.entries import (
    _make_security_entry,
)
from amussis.languages.typescript.detectors.security.patterns import (
    _CREATE_VIEW_RE,
    _EDGE_ENTRYPOINT_RE,
    _JSON_DEEP_CLONE_RE,
    _JSON_PARSE_RE,
    _SECURITY_INVOKER_RE,
    _SERVE_ASYNC_RE,
)


def _file_level_security_issues(
    *,
    filepath: str,
    normalized_path: str,
    lines: list[str],
    content: str,
) -> list[dict[str, object]]:
    """Detect file-level security patterns and return issues."""
    file_issues: list[dict[str, object]] = []

    if filepath.endswith(".sql"):
        _check_rls_bypass(filepath, content, lines, file_issues)
        return file_issues

    if _looks_like_edge_handler(normalized_path, content):
        checked, unchecked = _classify_handler_bodies(content)
        if unchecked or not checked:
            summary = "Edge function serves requests without authentication check"
            if unchecked:
                offsets = ", ".join(str(offset) for offset in unchecked)
                summary += (
                    f" ({len(unchecked)} of {len(checked) + len(unchecked)}"
                    f" handlers unchecked; unchecked handler offset(s): {offsets})"
                )
            file_issues.append(
                _make_security_entry(
                    filepath,
                    1,
                    content.splitlines()[0] if lines else "",
                    check_id="edge_function_missing_auth",
                    summary=summary,
                    severity="high",
                    confidence="medium",
                    remediation="Add authentication check (e.g., requireAuth, getServerSession, authenticateRequest, auth.getUser, verifyToken)",
                )
            )

    _check_json_parse_unguarded(filepath, lines, file_issues)
    return file_issues


def _looks_like_edge_handler(normalized_path: str, content: str) -> bool:
    """Detect edge-function style handlers without relying on index.ts naming."""
    in_edge_tree = "/functions/" in normalized_path.replace("\\", "/")
    masked = _mask_typescript_non_code(content)
    has_edge_entrypoint = bool(
        _SERVE_ASYNC_RE.search(masked) or _EDGE_ENTRYPOINT_RE.search(masked)
    )
    return in_edge_tree and has_edge_entrypoint


def _extract_handler_bodies(content: str) -> list[tuple[int, str]]:
    """Return (entrypoint offset, masked body) for every handler."""
    masked = _mask_typescript_non_code(content)
    matches = list(_SERVE_ASYNC_RE.finditer(masked))
    matches += _EDGE_ENTRYPOINT_RE.finditer(masked)
    bodies: list[tuple[int, str]] = []
    for match in sorted(matches, key=lambda item: item.start()):
        brace_pos = masked.find("{", match.end())
        if brace_pos == -1:
            continue
        close = _matching_brace(masked, brace_pos)
        if close is not None:
            bodies.append((match.start(), masked[brace_pos : close + 1]))
    return bodies


def _extract_handler_body(content: str) -> str | None:
    """Extract body of first serve() or exported handler function."""
    bodies = _extract_handler_bodies(content)
    return bodies[0][1] if bodies else None


def _handler_has_auth_check(content: str) -> bool:
    """Check if auth patterns exist inside handler body, not just file-level."""
    checked, unchecked = _classify_handler_bodies(content)
    return bool(checked) and not unchecked


def _classify_handler_bodies(content: str) -> tuple[list[int], list[int]]:
    """Split handler entrypoint offsets into checked and unchecked."""
    bodies = _extract_handler_bodies(content)
    if not bodies:
        masked = _blank_nested_function_bodies(_mask_typescript_non_code(content))
        if _has_auth_enforcement(masked):
            return [0], []
        return [], [0]
    checked: list[int] = []
    unchecked: list[int] = []
    for offset, body in bodies:
        own_scope = _blank_nested_function_bodies(body)
        inner = own_scope[1:-1] if own_scope.startswith("{") else own_scope
        if _has_auth_enforcement(inner):
            checked.append(offset)
        else:
            unchecked.append(offset)
    return checked, unchecked


def _mask_typescript_non_code(source: str) -> str:
    """Keep source offsets while blanking comments and quoted literals."""
    masked = list(source)
    i = 0
    while i < len(source):
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = len(source) if end == -1 else end
            for j in range(i, end):
                masked[j] = " "
            i = end
            continue
        if source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = len(source) if end == -1 else end + 2
            for j in range(i, end):
                if source[j] != "\n":
                    masked[j] = " "
            i = end
            continue
        if source[i] in {"'", '"', "`"}:
            quote = source[i]
            j = i + 1
            while j < len(source):
                if source[j] == "\\":
                    j += 2
                    continue
                if source[j] == quote:
                    j += 1
                    break
                j += 1
            for k in range(i, min(j, len(source))):
                if source[k] != "\n":
                    masked[k] = " "
            i = j
            continue
        i += 1
    return "".join(masked)




def _inside_function_body(source: str, start: int, target: int) -> bool:
    """Keep a try outside a nested function from guarding that function's body."""
    for match in re.finditer(r"\bfunction\b", source[start:target]):
        function_start = start + match.start()
        body_open = source.find("{", function_start, target)
        if body_open == -1:
            continue
        body_close = _matching_brace(source, body_open)
        if body_close is not None and body_open < target < body_close:
            return True

    for match in re.finditer(r"=>", source[start:target]):
        body_start = start + match.end()
        while body_start < target and source[body_start].isspace():
            body_start += 1
        if body_start > target:
            continue
        if source[body_start] == "{":
            body_close = _matching_brace(source, body_start)
            if body_close is not None and body_start < target < body_close:
                return True
            continue

        parens = brackets = braces = 0
        for i in range(body_start, target):
            char = source[i]
            if char == "(":
                parens += 1
            elif char == ")":
                if parens == 0:
                    break
                parens -= 1
            elif char == "[":
                brackets += 1
            elif char == "]":
                if brackets == 0:
                    break
                brackets -= 1
            elif char == "{":
                braces += 1
            elif char == "}":
                if braces == 0:
                    break
                braces -= 1
            elif char == ";" and parens == brackets == braces == 0:
                break
            elif char == "," and parens == brackets == braces == 0:
                break
        else:
            return True
    return False


def _is_in_try_scope(
    lines: list[str],
    target_line: int,
    target_column: int | None = None,
) -> bool:
    """Check whether a source position lies in a try body with a catch clause."""
    source = "\n".join(lines)
    line_start = sum(len(line) + 1 for line in lines[: target_line - 1])
    if target_column is None:
        target_column = len(lines[target_line - 1]) - len(lines[target_line - 1].lstrip())
    target = line_start + target_column
    code = _mask_typescript_non_code(source)

    for match in re.finditer(r"\btry\b", code[:target]):
        try_pos = match.start()
        body_open = try_pos + len(match.group())
        while body_open < len(code) and code[body_open].isspace():
            body_open += 1
        if body_open >= len(code) or code[body_open] != "{":
            continue
        body_close = _matching_brace(code, body_open)
        if body_close is None or not body_open < target < body_close:
            continue
        if _inside_function_body(code, body_open + 1, target):
            continue
        if re.match(r"\s*catch\b", code[body_close + 1 :]):
            return True
    return False


_VIEW_NAME_RE = re.compile(
    r"\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"((?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*)"
    r"(?:\s*\.\s*(?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*))*)"
)
_ALTER_VIEW_RE = re.compile(r"\bALTER\s+VIEW\b", re.IGNORECASE)

_SQL_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def _strip_sql_comments(text: str) -> str:
    """Strip SQL comments so a commented-out clause cannot vouch."""
    return _SQL_COMMENT_RE.sub(" ", text)


def _view_name_key(raw: str) -> str:
    """Normalize a (possibly qualified/quoted) view name for comparison."""
    parts = [
        segment.strip().strip('"').lower()
        for segment in raw.split(".")
        if segment.strip().strip('"')
    ]
    return ":".join(parts)


def _view_is_secured(
    stripped: str,
    match: "re.Match[str]",
    next_start: int,
) -> bool:
    """Return True when this view's own text or its ALTER carries the clause."""
    name_match = _VIEW_NAME_RE.match(stripped, match.end())
    if name_match is None:
        return False
    view_key = _view_name_key(name_match.group(1))
    own_end = stripped.find(";", match.start())
    create_end = next_start if own_end == -1 else min(own_end + 1, next_start)
    if _SECURITY_INVOKER_RE.search(stripped[match.start() : create_end]):
        return True
    for alter in _ALTER_VIEW_RE.finditer(stripped):
        alter_name = _VIEW_NAME_RE.match(stripped, alter.end())
        if alter_name is None or _view_name_key(alter_name.group(1)) != view_key:
            continue
        alter_end = stripped.find(";", alter.end())
        alter_end = len(stripped) if alter_end == -1 else alter_end + 1
        if _SECURITY_INVOKER_RE.search(stripped[alter.start() : alter_end]):
            return True
    return False


def _line_occurrences(count: int) -> list[str | None]:
    """Name discriminators for repeated matches of one rule on one line.

    An entry is named ``security::<check>::<path>::<line>``, so two matches of
    one rule on a single source line produced one issue ID and the issue store
    kept only the last: a second unguarded ``JSON.parse()`` on that line
    silently vanished from the report.

    Only the ambiguous line is suffixed. A line with a single finding keeps the
    unsuffixed ID, so saved suppressions and resolved rows keyed by it do not
    churn. The discriminator is the match's ordinal on that line, not its
    character offset: an offset moves whenever anything earlier on the line (or
    earlier in the file, for the SQL check) is edited, which would churn the ID
    of a finding nobody touched.
    """
    if count < 2:
        return [None] * count
    return [str(ordinal) for ordinal in range(1, count + 1)]

def _check_json_parse_unguarded(
    filepath: str,
    lines: list[str],
    entries: list[dict[str, object]],
) -> None:
    """Check for JSON.parse not inside a try block."""
    for line_num, line in enumerate(lines, 1):
        if line.lstrip().startswith("//"):
            continue
        unguarded = [
            match
            for match in _JSON_PARSE_RE.finditer(line)
            if not _JSON_DEEP_CLONE_RE.match(line, match.start())
            and not _is_in_try_scope(lines, line_num, match.start())
        ]
        for occurrence in _line_occurrences(len(unguarded)):
            entries.append(
                _make_security_entry(
                    filepath,
                    line_num,
                    line,
                    check_id="json_parse_unguarded",
                    summary="JSON.parse() without try/catch - may throw on malformed input",
                    severity="low",
                    confidence="low",
                    remediation="Wrap JSON.parse() in a try/catch block",
                    occurrence=occurrence,
                )
            )


def _check_rls_bypass(
    filepath: str,
    content: str,
    lines: list[str],
    entries: list[dict[str, object]],
) -> None:
    """Check for CREATE VIEW without security_invoker in SQL files."""
    stripped = _strip_sql_comments(content)
    unguarded_by_line: dict[int, int] = defaultdict(int)
    matches = list(_CREATE_VIEW_RE.finditer(stripped))
    for index, match in enumerate(matches):
        next_start = matches[index + 1].start() if index + 1 < len(matches) else len(stripped)
        if _view_is_secured(stripped, match, next_start):
            continue
        unguarded_by_line[content[: match.start()].count("\n") + 1] += 1
    for line_num, count in unguarded_by_line.items():
        line = lines[line_num - 1] if 0 < line_num <= len(lines) else ""
        for occurrence in _line_occurrences(count):
            entries.append(
                _make_security_entry(
                    filepath,
                    line_num,
                    line,
                    check_id="rls_bypass_views",
                    summary="SQL VIEW without security_invoker=true may bypass RLS",
                    severity="high",
                    confidence="medium",
                    remediation=(
                        "Add 'WITH (security_invoker = true)' to the view "
                        "definition, or an ALTER VIEW naming this view with "
                        "SET (security_invoker = true). The clause is bound "
                        "to this view's name: a clause on another view does "
                        "not clear it."
                    ),
                    occurrence=occurrence,
                )
            )


__all__ = [
    "_check_json_parse_unguarded",
    "_check_rls_bypass",
    "_extract_handler_body",
    "_file_level_security_issues",
    "_handler_has_auth_check",
    "_is_in_try_scope",
    "_looks_like_edge_handler",
]
