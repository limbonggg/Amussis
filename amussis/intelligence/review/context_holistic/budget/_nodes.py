"""Shared AST node groups for the budget scanners."""

from __future__ import annotations

import ast

FUNCTION_NODES: tuple[type[ast.AST], ...] = (ast.FunctionDef, ast.AsyncFunctionDef)
