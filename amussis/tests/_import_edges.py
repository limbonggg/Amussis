"""AST-derived structural facts shared by the architecture tests.

Several architecture tests used to grep a module's *source text* for strings
like ``"from amussis.languages.framework import"``. That shape of test fails
on a harmless docstring or comment edit and passes when the module imports the
same thing through an alias — the two failure modes are exactly backwards.

Reading the AST asserts the structure (what is imported, what is called) and
ignores prose. These helpers are shared so each test file does not re-implement
its own slightly-different scanner.

Note the difference between ``hasattr(module, "build_x")`` and
``called_names(module)``: the former is true for a name that is merely imported,
so it stays green when the call is deleted and the now-dead import is left
behind. When the property under test is "this module *uses* the helper", assert
on the call site.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import ModuleType


def imported_modules(module: ModuleType) -> set[str]:
    """Return every module name *module* imports, read from its AST.

    ``from a.b import C`` contributes both ``a.b`` and ``a.b.C``; ``import x.y``
    contributes ``x.y``. Relative imports are resolved against the module's own
    package so the result is always absolute.
    """
    tree = ast.parse(inspect.getsource(module))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = _absolute_target(module, node)
            if target:
                found.add(target)
            found.update(
                f"{target}.{alias.name}"
                for alias in node.names
                if alias.name != "*" and target
            )
    return found


def _absolute_target(module: ModuleType, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    package = module.__name__.rpartition(".")[0]
    parts = package.split(".") if package else []
    if node.level > 1:
        parts = parts[: len(parts) - (node.level - 1)]
    if node.module:
        parts.append(node.module)
    return ".".join(parts)


def imports_under(module: ModuleType, prefix: str) -> set[str]:
    """Return the imports of *module* that live at or under *prefix*."""
    return {
        name
        for name in imported_modules(module)
        if name == prefix or name.startswith(prefix + ".")
    }


def imports_from_module(module: ModuleType, target: str) -> set[str]:
    """Return the symbol names *module* imports from the exact module *target*."""
    tree = ast.parse(inspect.getsource(module))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and _absolute_target(module, node) == target:
            names.update(alias.name for alias in node.names)
    return names


def absolute_imports(path: Path, *, package: str | None = None) -> set[str]:
    """Return the absolute module names a *file* imports, read from its AST.

    *package* is the dotted package that contains the file (for
    ``pkg/a/b.py`` it is ``pkg.a``; for ``pkg/a/__init__.py`` it is ``pkg.a``
    too). Supplying it lets relative imports resolve to absolute names —
    ``from . import plan_api`` in that file yields ``pkg.a.plan_api``. Without
    it relative imports are skipped, since the package is not recoverable from
    the path alone.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            target = _resolve_import_target(node, package)
            if not target:
                continue
            found.add(target)
            found.update(
                f"{target}.{alias.name}" for alias in node.names if alias.name != "*"
            )
    return found


def _resolve_import_target(node: ast.ImportFrom, package: str | None) -> str:
    """Resolve an ``ImportFrom`` node to a dotted module name."""
    if not node.level:
        return node.module or ""
    if package is None:
        return ""
    parts = package.split(".") if package else []
    if node.level > 1:
        parts = parts[: max(len(parts) - (node.level - 1), 0)]
    if node.module:
        parts.append(node.module)
    return ".".join(parts)


def offending_files(
    root: Path, prefix: str, *, package: str | None = None
) -> dict[str, set[str]]:
    """Map every file under *root* to its imports at or under *prefix*.

    Pass *package* (the dotted package corresponding to *root*) to also catch
    relative imports, which a real boundary check needs: a sibling import
    written as ``from . import plan_api`` is the same violation as
    ``from pkg.plan_api import x``.
    """
    hits: dict[str, set[str]] = {}
    for module_path in sorted(root.rglob("*.py")):
        file_package = None
        if package is not None:
            relative = module_path.relative_to(root).parent
            file_package = (
                ".".join([package, *relative.parts]) if relative.parts else package
            )
        found = {
            name
            for name in absolute_imports(module_path, package=file_package)
            if name == prefix or name.startswith(prefix + ".")
        }
        if found:
            hits[str(module_path)] = found
    return hits


def called_names(module: ModuleType) -> set[str]:
    """Return the bare names *module* calls, e.g. ``{"build_x", "compose_y"}``.

    Only ``ast.Name`` callees are reported, so ``self.foo()`` and
    ``obj.foo()`` (attribute calls) are excluded — the helper answers "does this
    module invoke the shared builder directly", which is what a composition
    test needs and what ``hasattr`` cannot distinguish from a dead import.
    """
    tree = ast.parse(inspect.getsource(module))
    return {
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }


__all__ = [
    "absolute_imports",
    "called_names",
    "imported_modules",
    "imports_from_module",
    "imports_under",
    "offending_files",
]
