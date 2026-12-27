"""File-level TypeScript/SQL security checks."""

from __future__ import annotations

import re
from collections import defaultdict

from amussis.languages.typescript.detectors.security.auth_scope import (
    _blank_nested_function_bodies,
    _has_auth_enforcement,
    _mask_typescript_non_code,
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


def _matching_paren(source: str, opening: int) -> int | None:
    """Return the matching close paren for opening, if one is present."""
    depth = 0
    for i in range(opening, len(source)):
        if source[i] == "(":
            depth += 1
        elif source[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return None


def _skip_spaces(source: str, pos: int, limit: int | None = None) -> int:
    """Return the first non-space offset at or after pos (bounded by limit)."""
    stop = len(source) if limit is None else limit
    while pos < stop and source[pos].isspace():
        pos += 1
    return pos


def _extract_handler_bodies(content: str) -> list[tuple[int, str]]:
    """Return (entrypoint offset, raw body) for every handler.

    Brace/paren positions come from the masked copy (so braces inside
    literals do not truncate), but the slice itself is raw so downstream
    scope blanking can still see quoted method names. The body starts after
    the parameter list, so a ``= {}`` default does not masquerade as the
    body; an expression-body arrow yields its expression text instead.
    """
    masked = _mask_typescript_non_code(content)
    matches = list(_SERVE_ASYNC_RE.finditer(masked))
    matches += _EDGE_ENTRYPOINT_RE.finditer(masked)
    bodies: list[tuple[int, str]] = []
    for match in sorted(matches, key=lambda item: item.start()):
        body = _handler_body_for_match(content, masked, match)
        if body is not None:
            bodies.append((match.start(), body))
    return bodies


def _handler_body_for_match(
    content: str,
    masked: str,
    match: "re.Match[str]",
) -> str | None:
    """Slice the raw handler body for one masked entrypoint match."""
    paren_pos = masked.find("(", match.end())
    if paren_pos == -1:
        return None
    paren_close = _matching_paren(masked, paren_pos)
    if paren_close is None:
        return None
    pos = _skip_spaces(masked, paren_close + 1)
    if masked.startswith("=>", pos):
        pos = _skip_spaces(masked, pos + 2)
    if pos < len(masked) and masked[pos] == "{":
        close = _matching_brace(masked, pos)
        return content[pos : close + 1] if close is not None else None
    end = _handler_expression_end(masked, pos)
    return content[pos:end] if end > pos else None


def _handler_expression_end(masked: str, start: int) -> int:
    """Return the end offset of an expression-bodied handler."""
    end = start
    depth = 0
    while end < len(masked):
        char = masked[end]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif char == ";" and depth == 0:
            break
        end += 1
    return end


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
        masked = _blank_nested_function_bodies(content)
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






def _inside_function_body(source: str, start: int, target: int) -> bool:
    """Keep a try outside a nested function from guarding that function's body."""
    if _function_declaration_contains_target(source, start, target):
        return True
    return _arrow_function_contains_target(source, start, target)


def _function_declaration_contains_target(source: str, start: int, target: int) -> bool:
    for match in re.finditer(r"\bfunction\b", source[start:target]):
        function_start = start + match.start()
        body_open = source.find("{", function_start, target)
        if body_open == -1:
            continue
        body_close = _matching_brace(source, body_open)
        if body_close is not None and body_open < target < body_close:
            return True
    return False


def _arrow_function_contains_target(source: str, start: int, target: int) -> bool:
    for match in re.finditer(r"=>", source[start:target]):
        body_start = _skip_spaces(source, start + match.end(), target)
        if body_start > target:
            continue
        if source[body_start] == "{":
            body_close = _matching_brace(source, body_start)
            if body_close is not None and body_start < target < body_close:
                return True
            continue
        if _arrow_expression_reaches_target(source, body_start, target):
            return True
    return False


_OPEN_DELIMITER_DEPTH = {"(": 0, "[": 1, "{": 2}
_CLOSE_DELIMITER_DEPTH = {")": 0, "]": 1, "}": 2}


def _arrow_expression_reaches_target(source: str, body_start: int, target: int) -> bool:
    depths = [0, 0, 0]
    for index in range(body_start, target):
        char = source[index]
        opener = _OPEN_DELIMITER_DEPTH.get(char)
        if opener is not None:
            depths[opener] += 1
            continue
        closer = _CLOSE_DELIMITER_DEPTH.get(char)
        if closer is not None:
            if depths[closer] == 0:
                return False
            depths[closer] -= 1
            continue
        if char in ";," and not any(depths):
            return False
    return True


def _is_in_try_scope(
    lines: list[str],
    target_line: int,
    target_column: int | None = None,
) -> bool:
    """Check whether a source position lies in a try body with a catch clause."""
    source = "\n".join(lines)
    target = _source_offset(lines, target_line, target_column)
    code = _mask_typescript_non_code(source)

    for match in re.finditer(r"\btry\b", code[:target]):
        if _try_body_guards(code, match.end(), target):
            return True
    return False


def _source_offset(
    lines: list[str],
    target_line: int,
    target_column: int | None,
) -> int:
    line_start = sum(len(line) + 1 for line in lines[: target_line - 1])
    if target_column is None:
        line = lines[target_line - 1]
        target_column = len(line) - len(line.lstrip())
    return line_start + target_column


def _try_body_guards(code: str, try_end: int, target: int) -> bool:
    body_open = _skip_spaces(code, try_end)
    if body_open >= len(code) or code[body_open] != "{":
        return False
    body_close = _matching_brace(code, body_open)
    if body_close is None or not body_open < target < body_close:
        return False
    if _inside_function_body(code, body_open + 1, target):
        return False
    return bool(re.match(r"\s*catch\b", code[body_close + 1 :]))


_VIEW_NAME_RE = re.compile(
    r"\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"((?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*)"
    r"(?:\s*\.\s*(?:\"(?:[^\"]|\"\")+\"|[A-Za-z_][\w$]*))*)"
)
_ALTER_VIEW_RE = re.compile(r"\bALTER\s+VIEW\b", re.IGNORECASE)

_SQL_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def _strip_sql_comments(text: str) -> str:
    """Blank SQL comments so a commented-out clause cannot vouch.

    Length and newlines are preserved (as in ``_mask_typescript_non_code``)
    so offsets in the stripped text still index the original: a collapsed
    multi-line comment would otherwise shift every later CREATE VIEW line
    number and its issue ID.
    """
    return _SQL_COMMENT_RE.sub(
        lambda match: "".join(
            "\n" if char == "\n" else " " for char in match.group(0)
        ),
        text,
    )


def _view_name_key(raw: str) -> str:
    """Normalize a (possibly qualified/quoted) view name for comparison."""
    parts = [
        segment.strip().strip('"').lower()
        for segment in raw.split(".")
        if segment.strip().strip('"')
    ]
    return ":".join(parts)


def _statement_end(text: str, start: int) -> int:
    """Return the offset just past the next semicolon (or end of text)."""
    end = text.find(";", start)
    return len(text) if end == -1 else end + 1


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
    create_end = min(_statement_end(stripped, match.start()), next_start)
    if _SECURITY_INVOKER_RE.search(stripped[match.start() : create_end]):
        return True
    return _alter_view_secures(stripped, view_key)


def _alter_view_secures(stripped: str, view_key: str) -> bool:
    for alter in _ALTER_VIEW_RE.finditer(stripped):
        alter_name = _VIEW_NAME_RE.match(stripped, alter.end())
        if alter_name is None or _view_name_key(alter_name.group(1)) != view_key:
            continue
        alter_end = _statement_end(stripped, alter.end())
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
