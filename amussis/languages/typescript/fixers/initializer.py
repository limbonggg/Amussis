"""Shared initializer classification for TypeScript variable fixers."""

from __future__ import annotations

import re
from enum import Enum

from amussis.languages.typescript.fixers.syntax_scan import (
    LITERAL_SENTINEL,
    mask_code,
)

_AWAIT_RE = re.compile(r"\bawait\b")
_NEW_RE = re.compile(r"\bnew\b")
# A `(` that follows an identifier, a closing bracket or a member dot is a
# call; a grouping parenthesis is preceded by an operator or starts the text.
_CALL_RE = re.compile(r"[\w$\].)]\s*\(")
# Initializers starting like these cannot become a bare expression statement:
# they would parse as a block, a declaration or JSX instead.
_NOT_A_STATEMENT_RE = re.compile(r"(?:\{|<|(?:async\s+)?function\b|class\b)")
_NUM_DIGITS = r"[0-9](?:_?[0-9])*"
_DEC_INT = r"(?:0|[1-9](?:_?[0-9])*)"
_NUMERIC_LITERAL_RE = re.compile(
    rf"(?:"
    rf"0[xX][0-9a-fA-F](?:_?[0-9a-fA-F])*n?"
    rf"|0[bB][01](?:_?[01])*n?"
    rf"|0[oO][0-7](?:_?[0-7])*n?"
    rf"|{_DEC_INT}n"
    rf"|{_DEC_INT}(?:\.(?:{_NUM_DIGITS})?)?(?:[eE][+-]?{_NUM_DIGITS})?"
    rf"|\.{_NUM_DIGITS}(?:[eE][+-]?{_NUM_DIGITS})?"
    rf")"
)


class InitializerDisposition(Enum):
    """What a fixer may do with a variable declaration's initializer."""

    REMOVABLE = "removable"
    REWRITE_AS_STATEMENT = "rewrite_as_statement"
    KEEP = "keep"


def _has_top_level_comma(expr: str) -> bool:
    depth = 0
    for char in expr:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            return True
    return False


def _is_pure_expression(expr: str) -> bool:
    """True only for literals whose evaluation has no observable effect."""
    if expr in {"true", "false", "null", "undefined"} or expr == LITERAL_SENTINEL:
        return True
    return _NUMERIC_LITERAL_RE.fullmatch(expr) is not None


def _is_divisible_operand(expr: str) -> bool:
    """True for a pure literal that can divide without throwing."""
    if expr.endswith("n") and _NUMERIC_LITERAL_RE.fullmatch(expr):
        # BigInt division can throw on mixed operands or a zero divisor.
        return False
    return _is_pure_expression(expr)


def _is_pure_division_chain(expr: str) -> bool:
    """True for top-level ``/`` chains whose operands are all pure literals."""
    depth = 0
    parts: list[str] = []
    start = 0
    for index, char in enumerate(expr):
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "/" and depth == 0:
            if index + 1 < len(expr) and expr[index + 1] in "/=":
                return False
            parts.append(expr[start:index])
            start = index + 1
    if not parts:
        return False
    parts.append(expr[start:])
    return all(
        part.strip() and _is_divisible_operand(part.strip()) for part in parts
    )


def classify_initializer(text: str) -> InitializerDisposition:
    """Classify a declaration initializer for safe removal of its declaration.

    ``REMOVABLE`` requires the initializer to be provably side-effect free:
    string, template, regex and numeric literals, the keywords ``true``,
    ``false``, ``null`` and ``undefined``, and chains of top-level ``/``
    divisions whose operands are all pure literals.  Literals and comments
    are masked before analysis, so remaining slashes are division.  Bare
    identifiers are ``KEEP`` because reading one can invoke a global
    accessor or throw (``ReferenceError``/TDZ).  ``REWRITE_AS_STATEMENT``
    is returned for a call, whose effect must be kept by turning the
    declaration into a bare expression statement.  ``KEEP`` covers
    everything else that cannot be proven safe: member access (a getter may
    run), ``await``, arrows, ``++``/``--``, compound expressions and
    parenthesized or mixed-operator division.
    """
    scan = mask_code(text)
    if scan.open_block_comment:
        # The comment continues onto later lines: dropping the declaration
        # line would orphan the rest of the comment.
        return InitializerDisposition.KEEP
    if scan.tagged_template or scan.template_interpolation:
        return InitializerDisposition.KEEP
    masked = scan.text
    code = masked.rstrip()
    if not code.endswith(";"):
        # Not a complete single-line statement: the initializer continues.
        return InitializerDisposition.KEEP
    expr = code[:-1].strip()
    if not expr:
        return InitializerDisposition.KEEP
    if ";" in expr:
        # Another statement shares the declaration's line: removing or
        # rewriting the declaration would drop that statement or a binding
        # it still reads.
        return InitializerDisposition.KEEP
    if _AWAIT_RE.search(expr) or "++" in expr or "--" in expr:
        return InitializerDisposition.KEEP
    if "=>" in expr:
        # Rewriting an arrow expression as a bare statement is invalid JS.
        return InitializerDisposition.KEEP
    if _has_top_level_comma(expr):
        # Several declarators share the line: rewriting would drop one.
        return InitializerDisposition.KEEP
    if _CALL_RE.search(expr) or _NEW_RE.search(expr):
        if _NOT_A_STATEMENT_RE.match(expr):
            return InitializerDisposition.KEEP
        return InitializerDisposition.REWRITE_AS_STATEMENT
    if _is_pure_expression(expr) or _is_pure_division_chain(expr):
        return InitializerDisposition.REMOVABLE
    return InitializerDisposition.KEEP


def as_expression_statement(line: str, prefix_end: int) -> str:
    """Drop a declaration prefix, keeping the initializer as a statement."""
    indent = line[: len(line) - len(line.lstrip())]
    ending = line[len(line.rstrip("\r\n")) :]
    statement = line[prefix_end:].rstrip("\r\n").lstrip()
    # A leading `;` keeps ASI from joining the previous no-semicolon line.
    return f"{indent};{statement}{ending}"


__all__ = [
    "InitializerDisposition",
    "as_expression_statement",
    "classify_initializer",
]
