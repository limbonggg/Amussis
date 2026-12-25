"""Line-masking and ASI join guards shared by the TypeScript log fixers."""

from __future__ import annotations

from amussis.languages.typescript.fixers.syntax_scan import (
    LITERAL_SENTINEL,
    mask_code,
    tokenize_code,
)

_ASI_HAZARD_PREFIXES = ("(", "[", "`", "+", "-", "/")
_ASI_SAFE_SUFFIXES = (";", "{")
_DECLARATION_PREFIXES = frozenset(
    {";", "{", "}", ":", "else", "export", "default"}
)
_FUNCTION_SCAN_STOPS = frozenset(
    {
        ";",
        "{",
        "}",
        "=",
        ",",
        "(",
        "[",
        "=>",
        "return",
        "new",
        "typeof",
        "void",
        "await",
        "throw",
        "?",
        ":",
        "&&",
        "||",
        "??",
        "+",
        "-",
        "/",
        "%",
        "!",
        "~",
    }
)
_CONTROL_KEYWORDS = frozenset({"if", "for", "while", "with", "switch", "catch"})


def masked_lines(lines: list[str]) -> list[str]:
    """Mask comments/literals once so line classification stays aligned."""
    return mask_code("".join(lines)).text.splitlines(keepends=True)


def _strip_masked_comment_tail(masked_line: str) -> str:
    """Drop stray ``*/`` comment tails left at the start of a masked line."""
    rest = masked_line.lstrip()
    while rest.startswith("*") and "*/" in rest:
        rest = rest[rest.find("*/") + 2 :].lstrip()
    return rest


def _is_comment_only_line(masked_line: str) -> bool:
    """True when a masked line has no code (blank or comments only)."""
    return _strip_masked_comment_tail(masked_line) == ""


def _first_code_char(line: str, masked_line: str) -> str | None:
    """Return the first code character on a line, skipping leading comments."""
    masked = _strip_masked_comment_tail(masked_line)
    if not masked:
        return None
    if not masked.startswith(LITERAL_SENTINEL):
        return masked[0]
    rest = line.lstrip()
    while rest:
        if rest.startswith("//"):
            return None
        if rest.startswith("/*"):
            close = rest.find("*/", 2)
            if close == -1:
                return None
            rest = rest[close + 2 :].lstrip()
            continue
        if rest.startswith("*"):
            close = rest.find("*/")
            if close == -1:
                return None
            rest = rest[close + 2 :].lstrip()
            continue
        char = rest[0]
        if char in "'\"`/":
            return char
        close = rest.find("*/")
        if close == -1:
            return char
        rest = rest[close + 2 :].lstrip()
    return None


def remaining_neighbors(
    masked: list[str], removed: set[int], start: int, end: int
) -> tuple[int | None, int | None]:
    """Return nearest remaining previous/next code line indices."""
    previous: int | None = None
    for idx in range(start - 1, -1, -1):
        if idx in removed or _is_comment_only_line(masked[idx]):
            continue
        previous = idx
        break
    following: int | None = None
    for idx in range(end + 1, len(masked)):
        if idx in removed or _is_comment_only_line(masked[idx]):
            continue
        following = idx
        break
    return previous, following


def _function_declaration_at(tokens: list[str], paren_open: int) -> bool:
    """True when ``function ... (`` starts a declaration, not an expression."""
    index = paren_open - 1
    while index >= 0:
        token = tokens[index]
        if token == "function":
            before = index - 1
            if before >= 0 and tokens[before] == "async":
                before -= 1
            return before < 0 or tokens[before] in _DECLARATION_PREFIXES
        if token in _FUNCTION_SCAN_STOPS:
            return False
        index -= 1
    return False


def _class_declaration_at(tokens: list[str], open_index: int) -> bool:
    """True when the block at *open_index* is a class declaration body."""
    depth = 0
    index = open_index - 1
    while index >= 0:
        token = tokens[index]
        if token in {")", "]", "}"}:
            depth += 1
        elif token in {"(", "[", "{"}:
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0:
            if token == "class":
                before = index - 1
                return before < 0 or tokens[before] in _DECLARATION_PREFIXES
            if token in _FUNCTION_SCAN_STOPS:
                return False
        index -= 1
    return False


def _brace_closes_statement(tokens: list[str], open_index: int) -> bool:
    """True when ``{`` opens a statement block rather than an expression."""
    if open_index == 0:
        return True
    previous = tokens[open_index - 1]
    if previous in {";", "{", "}"}:
        return True
    if previous == "=>":
        return False
    if previous in {"else", "try", "finally", "do", "catch"}:
        return True
    if previous == ")":
        depth = 0
        index = open_index - 1
        while index >= 0:
            token = tokens[index]
            if token == ")":
                depth += 1
            elif token == "(":
                depth -= 1
                if depth == 0:
                    break
            index -= 1
        if index > 0:
            keyword = tokens[index - 1]
            if keyword in _CONTROL_KEYWORDS:
                return True
            if (
                keyword == "await"
                and index >= 2
                and tokens[index - 2] == "for"
            ):
                return True
            if _function_declaration_at(tokens, index):
                return True
    return _class_declaration_at(tokens, open_index)


def _ends_with_statement_block(lines: list[str], index: int) -> bool:
    """True when the last token through *index* closes a statement block."""
    tokens = [token.text for token in tokenize_code("".join(lines[: index + 1]))]
    if not tokens or tokens[-1] != "}":
        return False
    depth = 0
    open_index = None
    for token_index in range(len(tokens) - 1, -1, -1):
        token = tokens[token_index]
        if token == "}":
            depth += 1
        elif token == "{":
            depth -= 1
            if depth == 0:
                open_index = token_index
                break
    if open_index is None:
        return False
    return _brace_closes_statement(tokens, open_index)


def joins_across_asi(
    lines: list[str],
    masked: list[str],
    previous_idx: int | None,
    following_idx: int | None,
) -> bool:
    """True when removal would join lines that trigger ASI continuation."""
    if previous_idx is None or following_idx is None:
        return False
    first = _first_code_char(lines[following_idx], masked[following_idx])
    if first is None or first not in _ASI_HAZARD_PREFIXES:
        return False
    previous = masked[previous_idx].rstrip()
    if previous.endswith(_ASI_SAFE_SUFFIXES):
        return False
    if previous.endswith("}") and _ends_with_statement_block(lines, previous_idx):
        return False
    return True


__all__ = ["joins_across_asi", "masked_lines", "remaining_neighbors"]
