"""Static import-spec extraction for Python test coverage mapping.

Kept beside the coverage facade rather than inside it: the facade is a
grandfathered oversized module that may only shrink, and this cohesive
parser is the part that grew when multi-name imports were credited.
"""

from __future__ import annotations

import ast
import re

from amussis.languages.python._ast_cache import parse_python_ast, walk_nodes
from amussis.languages.python._test_coverage_paths import _normalized_path

PY_IMPORT_RE = re.compile(
    r"^\s*(?:from\s+([\w.]+)\s+import\s+\(?\s*(\w+)|import\s+([\w.]+))",
    re.MULTILINE,
)


def _relative_import_base(test_path: str, level: int) -> str | None:
    """Dotted package prefix for a relative import, or None when unresolvable.

    ``test_path``'s directory is the level-1 package and each further level
    walks one directory up. An empty ``test_path`` or a walk past the path
    top leaves nothing to resolve against.
    """
    if not test_path:
        return None
    normalized = _normalized_path(test_path).rstrip("/")
    base = normalized.rsplit("/", 1)[0] if "/" in normalized else ""
    for _ in range(level - 1):
        if "/" not in base:
            return None
        base = base.rsplit("/", 1)[0]
    if not base:
        return None
    return base.lstrip("/").replace("/", ".")


def _relative_import_package(package: str, test_path: str) -> str | None:
    """Resolve a from-import module against the importing test file.

    Absolute modules pass through unchanged. A dot-prefixed module walks
    up from the test file's package; ``None`` means the walk is unresolvable
    (no ``test_path`` or past the path top) and the import emits nothing.
    """
    level = len(package) - len(package.lstrip("."))
    if not level:
        return package
    base = _relative_import_base(test_path, level)
    if base is None:
        return None
    module = package[level:]
    return f"{base}.{module}" if module else base


def _ast_import_specs(content: str, test_path: str) -> list[str] | None:
    """Import specs from a parsed module, or ``None`` when it does not parse.

    The AST sees the whole statement: every name in
    ``from pkg import (alpha, beta)``, comma-separated ``import os, sys``,
    aliases, and parenthesized or backslash-continued lists.
    """
    try:
        tree = parse_python_ast(content)
    except (SyntaxError, ValueError):
        return None
    specs: list[str] = []
    imports = [
        node
        for node in walk_nodes(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    imports.sort(key=lambda node: (node.lineno, node.col_offset))
    for node in imports:
        if isinstance(node, ast.Import):
            specs.extend(alias.name for alias in node.names)
            continue
        package = _relative_import_package(
            "." * node.level + (node.module or ""), test_path
        )
        if package is None:
            continue
        specs.append(package)
        specs.extend(
            f"{package}.{alias.name}" for alias in node.names if alias.name != "*"
        )
    return specs


def _regex_import_specs(content: str, test_path: str) -> list[str]:
    """Best-effort import specs for content the AST cannot parse."""
    specs: list[str] = []
    for m in PY_IMPORT_RE.finditer(content):
        if m.group(3):
            specs.append(m.group(3))
        elif m.group(1):
            package = _relative_import_package(m.group(1), test_path)
            if package is None:
                continue
            specs.append(package)
            if m.group(2):
                specs.append(f"{package}.{m.group(2)}")
    return specs


def parse_import_specs(content: str, test_path: str) -> list[str]:
    """Static import specs from Python test content.

    Parses the content with the AST when possible so every name in an
    import list is credited; unparseable content falls back to a
    best-effort line pattern.
    """
    specs = _ast_import_specs(content, test_path)
    if specs is None:
        specs = _regex_import_specs(content, test_path)
    return specs


__all__ = ["PY_IMPORT_RE", "parse_import_specs"]
