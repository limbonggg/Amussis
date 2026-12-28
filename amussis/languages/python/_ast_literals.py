"""Shared AST literal helpers for the Python language plugin."""

from __future__ import annotations

import ast


def string_constant(node: ast.AST | None) -> str | None:
    """Return the value of a string literal node, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None
