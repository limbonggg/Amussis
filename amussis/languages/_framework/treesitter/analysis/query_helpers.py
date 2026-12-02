"""Shared tree-sitter query/node helpers.

Pure plumbing shared by the analysis detectors. Kept free of ``treesitter``
package-internal imports so detector modules that depend on it remain
one-directional leaves; ``extractors`` re-exports these names under the
original-module convention.
"""

from __future__ import annotations


def _make_query(language, source: str):
    """Create a tree-sitter Query."""
    from tree_sitter import Query
    return Query(language, source)


def _run_query(query, root_node) -> list[tuple[int, dict]]:
    """Run a query and return matches."""
    from tree_sitter import QueryCursor
    cursor = QueryCursor(query)
    return cursor.matches(root_node)


def _unwrap_node(node):
    """Unwrap a capture that may be a list of nodes."""
    if isinstance(node, list):
        return node[0] if node else None
    return node


def _node_text(node) -> str:
    """Get text from a node as a str."""
    text = node.text
    if isinstance(text, bytes):
        return text.decode("utf-8", errors="replace")
    return str(text)
