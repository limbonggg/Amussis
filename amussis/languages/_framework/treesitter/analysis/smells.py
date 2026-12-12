"""Tree-sitter based cross-language smell detectors.

Detects universal anti-patterns via AST traversal:
- Empty catch/except blocks
- Unreachable code after return/break/continue/throw
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..imports.cache import get_or_parse_tree
from .extractors import _get_parser, _require_parser

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

logger = logging.getLogger(__name__)


_CATCH_NODE_TYPES = frozenset({
    "catch_clause",
    "except_clause",
    "rescue",
    "rescue_clause",
    "catch",
    "handler",
})

_BLOCK_NODE_TYPES = frozenset({
    "block", "statement_block", "compound_statement", "body",
    "clause_body", "do_block", "stab_clause",
})

_IGNORABLE_NODE_TYPES = frozenset({
    "comment", "{", "}", ":", ";", "pass_statement", "do", "end",
    "catch", "rescue", "except", "finally",
})


def detect_empty_catches(
    file_list: list[str],
    spec: TreeSitterLangSpec,
) -> tuple[list[dict], int]:
    """Find empty catch/except blocks in source files.

    Returns ``(entries, checked)``: a list of {file, line, type} entries plus the
    number of files actually parsed. The count is the ``smells`` denominator, so
    a file the parse cache could not read must not be charged as a clean check.
    Same population contract as
    :func:`~amussis.languages._framework.treesitter.analysis.cohesion.detect_responsibility_cohesion`.

    Raises :class:`GrammarUnavailable` when the grammar cannot be initialised:
    an empty list would be indistinguishable from "no empty catches", which
    raises the score for a scan that never looked.
    """
    parser, language = _require_parser(spec.grammar, _get_parser)

    entries: list[dict] = []
    checked = 0
    for filepath in file_list:
        cached = get_or_parse_tree(filepath, parser, spec.grammar)
        if cached is None:
            continue
        _source, tree = cached
        checked += 1

        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in _CATCH_NODE_TYPES:
                if _is_empty_handler(node):
                    entries.append({
                        "file": filepath,
                        "line": node.start_point[0] + 1,
                        "type": node.type,
                    })
            for i in range(node.child_count - 1, -1, -1):
                stack.append(node.children[i])

    return entries, checked


def _is_empty_handler(catch_node) -> bool:
    """Check if a catch/except handler has an empty body."""
    body = None
    for child in catch_node.children:
        if child.type in _BLOCK_NODE_TYPES:
            body = child
            break

    if body is None and catch_node.type == "catch_clause":
        parent = getattr(catch_node, "parent", None)
        if parent is not None and parent.type == "try_statement":
            sibling = catch_node.next_named_sibling
            while sibling is not None and sibling.type in _IGNORABLE_NODE_TYPES:
                sibling = sibling.next_named_sibling
            if sibling is None or sibling.type not in _BLOCK_NODE_TYPES:
                return False
            body = sibling

    if body is None:
        meaningful = [
            c for c in catch_node.children
            if c.type not in _IGNORABLE_NODE_TYPES
            and c.type not in _CATCH_NODE_TYPES
            and not c.type.startswith("catch")
            and not c.type.startswith("except")
        ]
        has_statement = any(
            c.type.endswith("statement") or c.type.endswith("expression")
            for c in meaningful
        )
        return not has_statement and len(catch_node.children) > 0

    for child in body.children:
        if child.type not in _IGNORABLE_NODE_TYPES:
            return False
    return True


_TERMINATOR_TYPES = frozenset({
    "return_statement", "return",
    "break_statement", "break",
    "continue_statement", "continue",
    "throw_statement", "throw_expression",
    "raise_statement",
})

_HOISTED_DECLARATION_TYPES = frozenset({
    "local_function_statement",
})

_SEQUENCE_NODE_TYPES = frozenset({
    "block", "statement_block", "compound_statement",
    "program", "module", "source_file", "compilation_unit",
    "body", "function_body", "method_body",
    "clause_body", "do_block",
    "switch_body",
})


def detect_unreachable_code(
    file_list: list[str],
    spec: TreeSitterLangSpec,
) -> tuple[list[dict], int]:
    """Find code after return/break/continue/throw in the same block.

    Returns ``(entries, checked)``: a list of {file, line, after} entries plus
    the number of files actually parsed, the same population the empty-catch
    rule reports for the same file list.

    Raises :class:`GrammarUnavailable` when the grammar cannot be initialised:
    an empty list would read as "no unreachable code" for a file never parsed.
    """
    parser, language = _require_parser(spec.grammar, _get_parser)

    entries: list[dict] = []
    checked = 0
    for filepath in file_list:
        cached = get_or_parse_tree(filepath, parser, spec.grammar)
        if cached is None:
            continue
        _source, tree = cached
        checked += 1

        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in _SEQUENCE_NODE_TYPES:
                _check_sequence_for_unreachable(node, filepath, entries)

            for i in range(node.child_count - 1, -1, -1):
                stack.append(node.children[i])

    return entries, checked


def _check_sequence_for_unreachable(block_node, filepath: str, entries: list[dict]):
    """Check a statement sequence for code after terminators.

    ERROR nodes are skipped: where the parser lost sync the tree no longer
    describes the real control flow, so anything after a terminator there is a
    parse artifact rather than dead code.
    """
    children = block_node.children
    saw_terminator = False
    terminator_type = ""

    for child in children:
        if child.type in _IGNORABLE_NODE_TYPES:
            continue

        if saw_terminator:
            if child.type not in _IGNORABLE_NODE_TYPES and child.type not in (
                "}", "]", ")", "end", "else_clause", "elif_clause",
                "else", "elif", "catch_clause", "except_clause",
                "finally_clause", "case_clause", "default_clause",
                "rescue",
            ) and child.type not in _HOISTED_DECLARATION_TYPES and child.type != "ERROR":
                entries.append({
                    "file": filepath,
                    "line": child.start_point[0] + 1,
                    "after": terminator_type,
                })
            saw_terminator = False

        terminal = _terminator_type(child)
        if terminal is None and child.type == "yield_statement" and any(
            token.type == "break" for token in child.children
        ):
            terminal = child.type
        if terminal is not None:
            saw_terminator = True
            terminator_type = terminal


def _terminator_type(node) -> str | None:
    """Return the terminating statement type, including wrapped Dart throws."""
    if node.type in _TERMINATOR_TYPES:
        return node.type

    if node.type == "expression_statement":
        meaningful = [
            child for child in node.children
            if child.type not in _IGNORABLE_NODE_TYPES
        ]
        if len(meaningful) == 1 and meaningful[0].type == "throw_expression":
            return "throw_expression"
    return None


def detect_smells_single_pass(
    file_list: list[str],
    spec: TreeSitterLangSpec,
) -> tuple[list[dict], list[dict], int]:
    """Run both smell detectors in one tree walk per file.

    Returns ``(catch_entries, unreachable_entries, checked)`` with the
    same shapes, ordering and population contract as calling
    :func:`detect_empty_catches` and :func:`detect_unreachable_code`
    separately: each detector's entries stay in file order and document
    order, and ``checked`` counts files the parse cache could read.
    The two old walks traversed identical trees with identical stack
    discipline; merging them halves the traversal cost on large scans.
    """
    parser, language = _require_parser(spec.grammar, _get_parser)

    catch_entries: list[dict] = []
    unreachable_entries: list[dict] = []
    checked = 0
    for filepath in file_list:
        cached = get_or_parse_tree(filepath, parser, spec.grammar)
        if cached is None:
            continue
        _source, tree = cached
        checked += 1

        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            if node.type in _CATCH_NODE_TYPES:
                if _is_empty_handler(node):
                    catch_entries.append({
                        "file": filepath,
                        "line": node.start_point[0] + 1,
                        "type": node.type,
                    })
            if node.type in _SEQUENCE_NODE_TYPES:
                _check_sequence_for_unreachable(node, filepath, unreachable_entries)

            for i in range(node.child_count - 1, -1, -1):
                stack.append(node.children[i])

    return catch_entries, unreachable_entries, checked


__all__ = [
    "detect_empty_catches",
    "detect_smells_single_pass",
    "detect_unreachable_code",
]
