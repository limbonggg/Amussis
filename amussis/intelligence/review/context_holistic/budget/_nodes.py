"""Shared AST node groups for the budget scanners."""

from __future__ import annotations

import ast

#: `isinstance` accepts a tuple directly, so these checks avoid building a new
#: `types.UnionType` on every evaluation.
FUNCTION_NODES: tuple[type[ast.AST], ...] = (ast.FunctionDef, ast.AsyncFunctionDef)
