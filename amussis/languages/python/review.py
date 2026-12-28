"""Python-specific review heuristics and guidance."""

from __future__ import annotations

import ast
import re

from amussis.base.discovery.file_paths import rel_to_project
from amussis.languages.python._ast_cache import parse_python_ast

REVIEW_GUIDANCE = {
    "patterns": [
        "Check for `async def` functions that never `await` — they add overhead with no benefit",
        "Look for bare `except:` or `except Exception:` that swallow errors silently",
        "Verify `@lru_cache` isn't used on methods with mutable default args",
        "Flag `subprocess` calls without `timeout` parameter",
        "Check for mutable class-level variables (list/dict/set as class attributes)",
        "Verify `__all__` is defined when `from module import *` is used",
    ],
    "auth": [
        "Check `@login_required` consistency — sibling views in same module should all have it or none",
        "Flag `request.user` access in views without `@login_required` or equivalent auth decorator",
        "Look for unvalidated `request.data` / `request.POST` used directly in ORM queries",
        "Verify permission decorators match route sensitivity (admin views need `@staff_member_required`)",
    ],
    "naming": "Python uses snake_case for functions/variables, PascalCase for classes. "
    "Check for Java-style camelCase leaking in.",
}

HOLISTIC_REVIEW_DIMENSIONS = [
    "cross_module_architecture",
    "convention_outlier",
    "error_consistency",
    "abstraction_fitness",
    "dependency_health",
    "authorization_consistency",
    "test_strategy",
    "ai_generated_debt",
    "package_organization",
    "high_level_elegance",
    "mid_level_elegance",
    "low_level_elegance",
    "design_coherence",
    "initialization_coupling",
]

MIGRATION_PATTERN_PAIRS = [
    (
        "os.path→pathlib",
        re.compile(r"\bos\.path\b"),
        re.compile(r"\bpathlib\b|\bPath\("),
    ),
    ("format()→f-string", re.compile(r"\.format\("), re.compile(r'\bf"')),
    ("unittest→pytest", re.compile(r"\bunittest\b"), re.compile(r"\bpytest\b")),
    ("print→logging", re.compile(r"\bprint\("), re.compile(r"\blogging\.\w+\(")),
]

MIGRATION_MIXED_EXTENSIONS: set[str] = set()


def module_patterns(content: str) -> list[str]:
    """Return Python-specific module convention markers for a file."""
    out: list[str] = []
    if re.search(r"\bdef\s+\w+", content):
        out.append("functions")
    if re.search(r"^__all__\s*=", content, re.MULTILINE):
        out.append("explicit_api")
    return out


def _is_all_target(target: ast.expr) -> bool:
    return isinstance(target, ast.Name) and target.id == "__all__"


def _has_nonempty_literal(value: ast.expr | None) -> bool:
    return isinstance(value, (ast.List, ast.Tuple)) and bool(value.elts)


def _is_declared_all_assign(node: ast.stmt) -> bool:
    if isinstance(node, ast.Assign):
        has_all = any(_is_all_target(target) for target in node.targets)
        return has_all and _has_nonempty_literal(node.value)
    if isinstance(node, ast.AnnAssign):
        return _is_all_target(node.target) and _has_nonempty_literal(node.value)
    return False


def _collect_file_surface(
    tree: ast.Module,
    public_functions: set[str],
    public_classes: set[str],
) -> bool:
    defines_public = False
    for node in tree.body:
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef)
        ) and not node.name.startswith("_"):
            public_functions.add(node.name)
            defines_public = True
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            public_classes.add(node.name)
            defines_public = True
        elif _is_declared_all_assign(node):
            defines_public = True
    return defines_public


def api_surface(file_contents: dict[str, str]) -> dict[str, list[str]]:
    """Summarize public top-level Python API across scanned files."""
    public_functions: set[str] = set()
    public_classes: set[str] = set()
    definition_files: list[str] = []

    for filepath, content in file_contents.items():
        try:
            tree = parse_python_ast(content, filename=filepath)
        except SyntaxError:
            continue
        if _collect_file_surface(tree, public_functions, public_classes):
            definition_files.append(rel_to_project(filepath))

    surface: dict[str, list[str]] = {}
    if public_functions:
        surface["public_functions"] = sorted(public_functions)
    if public_classes:
        surface["public_classes"] = sorted(public_classes)
    if definition_files:
        surface["definition_files"] = sorted(definition_files)
    return surface
