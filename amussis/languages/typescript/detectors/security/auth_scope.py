"""Auth-enforcement scope helpers for TypeScript edge handlers."""

from __future__ import annotations

import re

from amussis.languages._framework.base.signal_patterns import AUTH_LOOKUP_TOKEN_RE
from amussis.languages.typescript.detectors.security.patterns import _AUTH_CHECK_RE

_AUTH_DENIAL_RE = re.compile(
    r"\b(?:401|403|unauthori[sz]ed|forbidden)\b"
    r"|NextResponse\.redirect\b|\bredirect\s*\("
    r"|\bthrow\b"
    r"|new\s+Response\s*\([^)]*status\s*:\s*(?:401|403)",
    re.IGNORECASE,
)
_NEGATED_AUTH_BRANCH_RE = re.compile(
    r"\bif\s*\(\s*!\s*([A-Za-z_]\w*)(?:\.[A-Za-z_]\w*)?\s*\)",
    re.IGNORECASE,
)
_NULL_AUTH_BRANCH_RE = re.compile(
    r"\b(?:if\s*\(\s*)?([A-Za-z_]\w*)(?:\.[A-Za-z_]\w*)?\s*={2,3}\s*(?:null|undefined)\b",
    re.IGNORECASE,
)
_AUTH_BINDING_RE = re.compile(
    r"\b(?:const|let|var)\s+(?:\{([^}]*)\}|([A-Za-z_]\w*))\s*=\s*await\b"
    r"|\b([A-Za-z_]\w*)\s*=\s*await\b"
)
# Method/getter/setter shorthand: a name (optionally preceded by modifiers)
# directly followed by a parameter list and a block body. Requiring the
# preceding `{`/`;`/`}`/newline keeps ordinary calls (`helper() {`) out.
# Control-flow keywords are excluded: their blocks are the handler's own
# scope, not nested helpers. Quoted names are matched on the *unmasked*
# source (masking blanks literals) and the span is applied to the masked copy.
_METHOD_BODY_RE = re.compile(
    r"(?:^|[;{}\n])\s*(?:(?:public|private|protected|static|async|get|set)\s+)*"
    r"(?:\"(?:[^\"]|\"\")+\"|'(?:[^']|'')+'|`(?:[^`]|``)+`|"
    r"(?!if\b|for\b|while\b|switch\b|catch\b|with\b)[A-Za-z_$][\w$]*)"
    r"\s*(?:<[^>]*>)?\s*\([^)]*\)\s*\{"
)


def _matching_brace(source: str, opening: int) -> int | None:
    """Return the matching close brace for opening, if one is present."""
    depth = 0
    for i in range(opening, len(source)):
        if source[i] == "{":
            depth += 1
        elif source[i] == "}":
            depth -= 1
            if depth == 0:
                return i
    return None


def _blank_span(masked: list[str], start: int, end: int) -> None:
    """Blank ``masked[start:end]`` in place, preserving newlines and offsets."""
    for index in range(start, min(end, len(masked))):
        if masked[index] != "\n":
            masked[index] = " "


def _skip_space(content: str, pos: int) -> int:
    """Return the first index at or after ``pos`` holding non-whitespace."""
    while pos < len(content) and content[pos].isspace():
        pos += 1
    return pos


def _nearest_auth_binding(content: str, start: int) -> re.Match[str] | None:
    """Return the closest ``= await`` binding before ``start``, if any."""
    nearest: re.Match[str] | None = None
    for binding in _AUTH_BINDING_RE.finditer(content, max(0, start - 240), start):
        if binding.end() <= start:
            nearest = binding
    return nearest


def _destructured_binding_aliases(destructured: str) -> list[str]:
    """Return identifiers bound by a destructured assignment pattern."""
    aliases: list[str] = []
    for part in destructured.split(","):
        alias = part.rpartition(":")[2].strip().strip("?").split("=")[0].strip()
        if re.fullmatch(r"[A-Za-z_]\w*", alias):
            aliases.append(alias)
    return aliases


def _auth_lookup_bindings(content: str) -> list[str]:
    """Return identifiers bound by the nearest assignment awaiting a lookup.

    For each lookup token, the binding must be the closest ``= await``
    before it with no statement boundary between the binding and the token,
    so an earlier awaited value cannot vouch for the lookup's branch.
    """
    bindings: list[str] = []
    for match in AUTH_LOOKUP_TOKEN_RE.finditer(content):
        start = match.start()
        nearest = _nearest_auth_binding(content, start)
        if nearest is None:
            continue
        if re.search(r"[;{}]", content[nearest.end() : start]):
            continue
        destructured, plain, bare = nearest.group(1), nearest.group(2), nearest.group(3)
        if destructured is not None:
            bindings.extend(_destructured_binding_aliases(destructured))
        else:
            bindings.append(plain or bare)
    return bindings


def _branch_statement_end(content: str, pos: int) -> int:
    """Return the end of a brace-less branch statement starting at ``pos``."""
    depth = 0
    end = pos
    while end < len(content):
        char = content[end]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif char == ";" and depth == 0:
            return end + 1
        end += 1
    return end


def _branch_window(content: str, start: int) -> str:
    """Return the consequent text guarded by a branch ending at ``start``."""
    pos = _skip_space(content, start)
    if pos < len(content) and content[pos] == "{":
        close = _matching_brace(content, pos)
        return content[pos : close + 1] if close is not None else content[pos:]
    return content[pos : _branch_statement_end(content, pos)]


def _has_auth_enforcement(content: str) -> bool:
    """Return True when handler code actually enforces auth, not just looks it up."""
    if _AUTH_CHECK_RE.search(content):
        return True
    if not AUTH_LOOKUP_TOKEN_RE.search(content) or not _AUTH_DENIAL_RE.search(content):
        return False
    bindings = set(_auth_lookup_bindings(content))
    for pattern in (_NEGATED_AUTH_BRANCH_RE, _NULL_AUTH_BRANCH_RE):
        for match in pattern.finditer(content):
            if match.group(1) not in bindings:
                continue
            if _AUTH_DENIAL_RE.search(_branch_window(content, match.end())):
                return True
    return False


def _arrow_expression_end(source: str, pos: int) -> int:
    """Return the end of an unbraced arrow-function expression body."""
    depth = 0
    end = pos
    while end < len(source):
        char = source[end]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif char in ";," and depth == 0:
            break
        end += 1
    return end


def _function_body_spans(source: str) -> list[tuple[int, int]]:
    """Return spans of bodies introduced by ``function`` keywords."""
    spans: list[tuple[int, int]] = []
    for match in re.finditer(r"\bfunction\b", source):
        body_open = source.find("{", match.end())
        if body_open == -1:
            continue
        body_close = _matching_brace(source, body_open)
        if body_close is not None:
            spans.append((body_open, body_close + 1))
    return spans


def _arrow_body_spans(source: str) -> list[tuple[int, int]]:
    """Return spans of arrow-function bodies."""
    spans: list[tuple[int, int]] = []
    for match in re.finditer(r"=>", source):
        pos = _skip_space(source, match.end())
        if pos >= len(source):
            continue
        if source[pos] == "{":
            body_close = _matching_brace(source, pos)
            if body_close is not None:
                spans.append((pos, body_close + 1))
            continue
        end = _arrow_expression_end(source, pos)
        if end > pos:
            spans.append((pos, end))
    return spans


def _method_body_spans(raw_source: str, source: str) -> list[tuple[int, int]]:
    """Return spans of shorthand method bodies matched on the raw source."""
    spans: list[tuple[int, int]] = []
    for match in _METHOD_BODY_RE.finditer(raw_source):
        body_open = match.end() - 1
        body_close = _matching_brace(source, body_open)
        if body_close is not None:
            spans.append((body_open, body_close + 1))
    return spans


def _blank_nested_function_bodies(raw_source: str) -> str:
    """Blank nested function/arrow/method bodies; outer scope survives.

    Auth evidence inside a nested helper must not vouch for the outer handler.
    Bodies are sliced from raw source, so quoted method names are visible to
    the detector; spans are then applied to the masked copy. Offsets are
    preserved (newlines kept), matching the masking convention.
    """
    source = _mask_typescript_non_code(raw_source)
    masked = list(source)
    spans = _function_body_spans(source)
    spans.extend(_arrow_body_spans(source))
    spans.extend(_method_body_spans(raw_source, source))
    for start, end in spans:
        _blank_span(masked, start, end)
    return "".join(masked)


def _mask_line_comment(source: str, masked: list[str], start: int) -> int:
    """Blank a line comment starting at ``start`` and return the next index."""
    end = source.find("\n", start)
    end = len(source) if end == -1 else end
    _blank_span(masked, start, end)
    return end


def _mask_block_comment(source: str, masked: list[str], start: int) -> int:
    """Blank a block comment starting at ``start`` and return the next index."""
    end = source.find("*/", start + 2)
    end = len(source) if end == -1 else end + 2
    _blank_span(masked, start, end)
    return end


def _quoted_literal_end(source: str, start: int) -> int:
    """Return the index just past the quoted literal starting at ``start``."""
    quote = source[start]
    pos = start + 1
    while pos < len(source):
        if source[pos] == "\\":
            pos += 2
            continue
        if source[pos] == quote:
            return pos + 1
        pos += 1
    return pos


def _mask_typescript_non_code(source: str) -> str:
    """Keep source offsets while blanking comments and quoted literals."""
    masked = list(source)
    i = 0
    while i < len(source):
        if source.startswith("//", i):
            i = _mask_line_comment(source, masked, i)
            continue
        if source.startswith("/*", i):
            i = _mask_block_comment(source, masked, i)
            continue
        if source[i] in {"'", '"', "`"}:
            end = _quoted_literal_end(source, i)
            _blank_span(masked, i, end)
            i = end
            continue
        i += 1
    return "".join(masked)

__all__ = [
    "_mask_typescript_non_code",
    "_blank_nested_function_bodies",
    "_has_auth_enforcement",
    "_matching_brace",
]
