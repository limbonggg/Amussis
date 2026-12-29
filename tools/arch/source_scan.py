"""Shared source-tree and AST helpers for the architecture instruments.

The architecture lints all scan the same ``amussis`` package tree with ``ast``
and never import it.  Keeping the tree walk, module naming, and AST helpers
here keeps each ratchet's own rules readable and avoids three copies drifting
apart.
"""

from __future__ import annotations

import ast
from pathlib import Path


def iter_source_files(
    root: Path,
    *,
    exclude_dirs: frozenset[str],
    tool_name: str,
    empty_refusal: str,
) -> list[Path]:
    """Sorted ``*.py`` files under *root*, skipping excluded path components."""
    if not root.is_dir():
        raise SystemExit(f"{tool_name}: package root {root} is missing")
    out = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        if any(part in exclude_dirs for part in rel.parts):
            continue
        out.append(path)
    if not out:
        raise SystemExit(
            f"{tool_name}: no Python files under {root}; {empty_refusal}"
        )
    return sorted(out)


def module_name(path: Path, repo: Path) -> str:
    """Dotted module name for *path* relative to *repo*."""
    parts = list(path.relative_to(repo).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def parse_file(path: Path) -> ast.Module | None:
    """Parse *path* as Python, returning ``None`` on a syntax error."""
    src = path.read_text(encoding="utf-8", errors="replace")
    try:
        return ast.parse(src, filename=str(path))
    except SyntaxError:
        return None


def absolute_base(node: ast.ImportFrom, me: str, is_package: bool) -> str:
    """Resolve a relative import's base module against *me*."""
    if not node.level:
        return node.module or ""
    parts = me.split(".")
    pkg_parts = parts if is_package else parts[:-1]
    keep = len(pkg_parts) - (node.level - 1)
    if keep <= 0:
        return node.module or ""
    base = ".".join(pkg_parts[:keep])
    return f"{base}.{node.module}" if node.module else base
