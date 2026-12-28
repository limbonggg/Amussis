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


def _iter_parsed_trees(
    file_list: list[str],
    parser,
    grammar: str,
):
    for filepath in file_list:
        cached = get_or_parse_tree(filepath, parser, grammar)
        if cached is None:
            continue
        yield filepath, cached[1]


def _iter_tree_nodes(root):
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        for i in range(node.child_count - 1, -1, -1):
            stack.append(node.children[i])


def _walk_empty_catches(tree, filepath: str, entries: list[dict]) -> None:
    for node in _iter_tree_nodes(tree.root_node):
        if node.type in _CATCH_NODE_TYPES and _is_empty_handler(node):
            entries.append({
                "file": filepath,
                "line": node.start_point[0] + 1,
                "type": node.type,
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
    for filepath, tree in _iter_parsed_trees(file_list, parser, spec.grammar):
        checked += 1
        _walk_empty_catches(tree, filepath, entries)

    return entries, checked


def _find_block_body(catch_node):
    for child in catch_node.children:
        if child.type in _BLOCK_NODE_TYPES:
            return child
    return None


def _next_meaningful_sibling(node):
    sibling = node.next_named_sibling
    while sibling is not None and sibling.type in _IGNORABLE_NODE_TYPES:
        sibling = sibling.next_named_sibling
    return sibling


_MISSING_CATCH_BODY = object()


def _resolve_catch_body(catch_node):
    body = _find_block_body(catch_node)
    if body is not None:
        return body
    if catch_node.type != "catch_clause":
        return None
    parent = getattr(catch_node, "parent", None)
    if parent is None or parent.type != "try_statement":
        return None
    sibling = _next_meaningful_sibling(catch_node)
    if sibling is None or sibling.type not in _BLOCK_NODE_TYPES:
        return _MISSING_CATCH_BODY
    return sibling


def _is_meaningful_catch_child(child) -> bool:
    return (
        child.type not in _IGNORABLE_NODE_TYPES
        and child.type not in _CATCH_NODE_TYPES
        and not child.type.startswith("catch")
        and not child.type.startswith("except")
    )


def _is_statement_like(node) -> bool:
    return node.type.endswith("statement") or node.type.endswith("expression")


def _handler_without_block_is_empty(catch_node) -> bool:
    meaningful = [
        child for child in catch_node.children if _is_meaningful_catch_child(child)
    ]
    has_statement = any(_is_statement_like(child) for child in meaningful)
    return not has_statement and len(catch_node.children) > 0


def _block_is_empty(body) -> bool:
    for child in body.children:
        if child.type not in _IGNORABLE_NODE_TYPES:
            return False
    return True


def _is_empty_handler(catch_node) -> bool:
    """Check if a catch/except handler has an empty body."""
    body = _resolve_catch_body(catch_node)
    if body is _MISSING_CATCH_BODY:
        return False
    if body is None:
        return _handler_without_block_is_empty(catch_node)
    return _block_is_empty(body)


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


_NON_DEAD_SIBLING_TYPES = frozenset({
    "}", "]", ")", "end", "else_clause", "elif_clause",
    "else", "elif", "catch_clause", "except_clause",
    "finally_clause", "case_clause", "default_clause",
    "rescue",
})


def _is_unreachable_child(child) -> bool:
    if child.type in _NON_DEAD_SIBLING_TYPES:
        return False
    if child.type in _HOISTED_DECLARATION_TYPES:
        return False
    return child.type != "ERROR"


def _child_terminator_type(child) -> str | None:
    terminal = _terminator_type(child)
    if terminal is not None:
        return terminal
    if child.type != "yield_statement":
        return None
    if any(token.type == "break" for token in child.children):
        return child.type
    return None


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
            if _is_unreachable_child(child):
                entries.append({
                    "file": filepath,
                    "line": child.start_point[0] + 1,
                    "after": terminator_type,
                })
            saw_terminator = False

        terminal = _child_terminator_type(child)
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


def _walk_smells(
    tree,
    filepath: str,
    catch_entries: list[dict],
    unreachable_entries: list[dict],
) -> None:
    for node in _iter_tree_nodes(tree.root_node):
        if node.type in _CATCH_NODE_TYPES and _is_empty_handler(node):
            catch_entries.append({
                "file": filepath,
                "line": node.start_point[0] + 1,
                "type": node.type,
            })
        if node.type in _SEQUENCE_NODE_TYPES:
            _check_sequence_for_unreachable(node, filepath, unreachable_entries)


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
    for filepath, tree in _iter_parsed_trees(file_list, parser, spec.grammar):
        checked += 1
        _walk_smells(tree, filepath, catch_entries, unreachable_entries)

    return catch_entries, unreachable_entries, checked


__all__ = [
    "detect_empty_catches",
    "detect_smells_single_pass",
    "detect_unreachable_code",
]
