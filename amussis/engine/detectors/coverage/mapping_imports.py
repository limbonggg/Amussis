"""Import-resolution helpers shared by coverage mapping."""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path

from amussis.engine.detectors.test_coverage._lang_loader import (
    _load_lang_test_coverage_module,
)
from amussis.engine.detectors.test_coverage.io import (
    accepts_read_text_fn,
    pass_reader,
    read_coverage_file,
)


def _infer_lang_name(test_files: set[str], production_files: set[str]) -> str | None:
    """Infer language from known file extensions when explicit lang is unavailable."""
    paths = list(test_files) + list(production_files)
    ext_to_lang = {
        ".py": "python",
        ".pyi": "python",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".js": "javascript",
        ".jsx": "javascript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".cs": "csharp",
        ".php": "php",
        ".go": "go",
        ".rs": "rust",
    }
    counts: dict[str, int] = {}
    for file_path in paths:
        suffix = Path(file_path).suffix.lower()
        lang_name = ext_to_lang.get(suffix)
        if not lang_name:
            continue
        counts[lang_name] = counts.get(lang_name, 0) + 1
    if counts:
        return max(counts.items(), key=lambda item: item[1])[0]
    return None


def _discover_additional_test_mapping_files(
    test_files: set[str],
    production_files: set[str],
    lang_name: str | None = None,
) -> set[str]:
    """Allow language hooks to contribute mapping-only files for coverage discovery."""
    if lang_name is None:
        lang_name = _infer_lang_name(test_files, production_files)
    mod = _load_lang_test_coverage_module(lang_name)
    discover = getattr(mod, "discover_test_mapping_files", None)
    if not callable(discover):
        return set()

    discovered = discover(test_files, production_files)
    if not discovered:
        return set()

    result: set[str] = set()
    for path in discovered:
        if not path:
            continue
        result.add(str(Path(path).resolve()))
    return result


def _resolve_import(
    spec: str,
    test_path: str,
    production_files: set[str],
    lang_name: str | None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> str | None:
    mod = _load_lang_test_coverage_module(lang_name)
    resolver = getattr(mod, "resolve_import_spec", None)
    if callable(resolver):
        if read_text_fn is not None and accepts_read_text_fn(resolver):
            return resolver(
                spec, test_path, production_files, read_text_fn=read_text_fn
            )
        return resolver(spec, test_path, production_files)
    return None


def _resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    lang_name: str | None = None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Resolve one-hop re-exports using language-specific helpers."""
    if lang_name is None:
        lang_name = _infer_lang_name({filepath}, production_files)
    mod = _load_lang_test_coverage_module(lang_name)
    resolver = getattr(mod, "resolve_barrel_reexports", None)
    if callable(resolver):
        if read_text_fn is not None and accepts_read_text_fn(resolver):
            return resolver(
                filepath, production_files, read_text_fn=read_text_fn
            )
        return resolver(filepath, production_files)
    return set()


# Dynamic-load call names per language whose *literal* string arguments the
# mapper resolves statically. Languages not listed keep their current
# behavior; language hooks may grow richer handling without engine changes.
# ``_PATH_LOAD_CALLS`` are by-path loaders: their credited argument is a file
# path (arg 2 of spec_from_file_location), not a module name, so parametrize
# crediting does not apply to them.
_DYNAMIC_LOAD_CALLS: dict[str, frozenset[str]] = {
    "python": frozenset({"import_module", "__import__"}),
}

_PATH_LOAD_CALLS: dict[str, frozenset[str]] = {
    "python": frozenset({"spec_from_file_location"}),
}

_PATH_TRACE_DEPTH_LIMIT = 8


def _table_rows(
    node: ast.AST | None, assigned: dict[str, list[ast.expr]], depth: int = 0
) -> ast.List | ast.Tuple | None:
    """Resolve a table expression to its list/tuple of rows.

    Follows same-file name bindings and ``+`` concatenations of table
    literals, so ``ROWS = A + B`` decorating a parametrize stays visible.
    Everything beyond that (computed rows) stays blind.
    """
    if depth > _PATH_TRACE_DEPTH_LIMIT:
        return None
    if isinstance(node, (ast.List, ast.Tuple)):
        return node
    if isinstance(node, ast.Name):
        return _table_rows(_last_assigned(assigned, node.id), assigned, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _table_rows(node.left, assigned, depth + 1)
        right = _table_rows(node.right, assigned, depth + 1)
        if left is None:
            return right
        if right is None:
            return left
        return ast.Tuple(elts=list(left.elts) + list(right.elts), ctx=ast.Load())
    return None


def _string_constant(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _assignments(tree: ast.AST) -> dict[str, list[ast.expr]]:
    """All simple ``name = <expr>`` bindings in one file, in walk order."""
    assignments: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments.setdefault(target.id, []).append(node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name):
                assignments.setdefault(node.target.id, []).append(node.value)
    return assignments


def _last_assigned(
    assignments: dict[str, list[ast.expr]], name: str
) -> ast.expr | None:
    """Latest binding expression for a name, or None when unbound."""
    values = assignments.get(name)
    return values[-1] if values else None


def _sole_literal_binding(values: list[ast.expr] | None) -> str | None:
    """The one string literal every binding of a name shares, else None.

    A name bound anywhere to a computed value stays blind even when another
    binding of the same name holds a plausible module name: crediting that
    literal would mint a false credit for a genuinely dynamic load.
    """
    if not values:
        return None
    constants = {_string_constant(value) for value in values}
    if None in constants or len(constants) != 1:
        return None
    return next(iter(constants))


def _path_literal_parts(
    node: ast.AST, assigned: dict[str, list[ast.expr]], depth: int = 0
) -> list[str] | None:
    """Collect the literal ``/``-joined suffix of a Path-building expression.

    Traces string constants, ``/`` concatenations, and single-assignment
    variable chains. When a computed root (e.g. ``Path(__file__)``) breaks the
    chain, the literal remainder is still returned so crediting degrades to a
    suffix instead of failing outright.
    """
    if depth > _PATH_TRACE_DEPTH_LIMIT:
        return None
    value = _string_constant(node)
    if value is not None:
        return [value]
    if isinstance(node, ast.Name):
        bound = _last_assigned(assigned, node.id)
        if bound is not None:
            return _path_literal_parts(bound, assigned, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _path_literal_parts(node.left, assigned, depth + 1)
        right = _path_literal_parts(node.right, assigned, depth + 1)
        if right is None:
            return left
        if left is None:
            return right
        return left + right
    if isinstance(node, ast.Call):
        for arg in node.args:
            parts = _path_literal_parts(arg, assigned, depth + 1)
            if parts is not None:
                return parts
    return None


def _emit_parametrize_dynamic_specs(
    tree: ast.AST,
    call_names: frozenset[str],
    assigned: dict[str, list[ast.expr]],
    emit: Callable[[str | None], None],
) -> None:
    """Credit parametrize rows whose values flow into a dynamic-load call.

    Bounded same-file dataflow: only strings a ``parametrize`` decorator binds
    to a parameter that is passed as the *direct argument* of a dynamic-load
    call in the same function are emitted. Anything else (messages, fixture
    names, computed rows) stays blind.
    """
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        rows_by_name: dict[str, list[str]] = {}
        for deco in node.decorator_list:
            if not isinstance(deco, ast.Call):
                continue
            dfunc = deco.func
            dname = (
                dfunc.attr if isinstance(dfunc, ast.Attribute) else getattr(dfunc, "id", None)
            )
            if dname != "parametrize" or len(deco.args) < 2:
                continue
            argnames = _string_constant(deco.args[0])
            if not argnames:
                continue
            values = _table_rows(deco.args[1], assigned)
            if values is None:
                continue
            names = [name.strip() for name in argnames.split(",")]
            for raw_row in values.elts:
                row: ast.expr | None = raw_row
                if isinstance(row, ast.Name):
                    # Rows may be grouped through same-file constants.
                    row = _last_assigned(assigned, row.id)
                    if row is None:
                        continue
                if len(names) == 1:
                    value = _string_constant(row)
                    if value is None and isinstance(row, (ast.Tuple, ast.List)) and row.elts:
                        value = _string_constant(row.elts[0])
                    if value is not None:
                        rows_by_name.setdefault(names[0], []).append(value)
                elif isinstance(row, (ast.Tuple, ast.List)):
                    for name, elt in zip(names, row.elts):
                        value = _string_constant(elt)
                        if value is not None:
                            rows_by_name.setdefault(name, []).append(value)
        if not rows_by_name:
            continue
        for call in ast.walk(node):
            if not isinstance(call, ast.Call):
                continue
            cfunc = call.func
            cname = (
                cfunc.attr if isinstance(cfunc, ast.Attribute) else getattr(cfunc, "id", None)
            )
            if cname not in call_names or not call.args:
                continue
            arg = call.args[0]
            if isinstance(arg, ast.Name) and arg.id in rows_by_name:
                for spec in rows_by_name[arg.id]:
                    emit(spec)


def _extract_dynamic_literal_specs(
    content: str, lang_name: str | None
) -> list[str]:
    """Bounded static crediting for dynamically imported modules.

    The import-based mapper cannot see modules loaded at runtime, so tests
    that genuinely exercise them produce false-positive untested/transitive
    findings. This closes the *literal* slice of that blind spot and only
    that slice:

    * ``import_module("pkg.mod")`` / ``__import__("pkg.mod")`` with a string
      literal (directly, or via a same-file name bound — everywhere it is
      assigned — to that one literal);
    * ``spec_from_file_location(name, path)`` where ``path`` is a literal or
      a same-file ``Path``-chain of string constants (multi-statement chains
      included; a computed root degrades the trace to its literal suffix);
    * ``pytest.mark.parametrize`` rows whose parameter feeds a dynamic-load
      call in the same function — including rows bound to a same-file table
      constant (``ROWS = A + B`` and grouped row constants included).

    Computed names (f-strings, concatenation, config lookups) remain blind —
    resolving them statically is impossible, and pretending otherwise would
    mint false credits. Emitted specs resolve through the ordinary import
    pipeline, so strings that match no production file credit nothing.
    """
    call_names = _DYNAMIC_LOAD_CALLS.get(lang_name or "", frozenset())
    path_calls = _PATH_LOAD_CALLS.get(lang_name or "", frozenset())
    if not call_names and not path_calls:
        return []
    if not any(marker in content for marker in call_names | path_calls):
        return []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []

    assigned = _assignments(tree)
    specs: dict[str, None] = {}

    def emit(spec: str | None) -> None:
        if spec:
            specs.setdefault(spec)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        )
        if name in call_names and node.args:
            emit(_string_constant(node.args[0]))
            if isinstance(node.args[0], ast.Name):
                emit(_sole_literal_binding(assigned.get(node.args[0].id)))
        elif name in path_calls and len(node.args) >= 2:
            parts = _path_literal_parts(node.args[1], assigned)
            if parts and parts[-1].endswith(".py"):
                emit("/".join(parts))
                emit(parts[-1])

    _emit_parametrize_dynamic_specs(tree, call_names, assigned, emit)
    return list(specs)



def _parse_test_imports(
    test_path: str,
    production_files: set[str],
    prod_by_module: dict[str, str],
    lang_name: str | None = None,
) -> set[str]:
    """Parse import statements from a test file and resolve production files."""
    tested: set[str] = set()
    read_result = read_coverage_file(test_path, context="coverage_import_mapping_parse")
    if not read_result.ok:
        return tested
    content = read_result.content

    if lang_name is None:
        lang_name = _infer_lang_name({test_path}, production_files)

    mod = _load_lang_test_coverage_module(lang_name)
    parse_specs = getattr(mod, "parse_test_import_specs", None)
    if not callable(parse_specs):
        return tested

    specs = parse_specs(content)
    specs.extend(_extract_dynamic_literal_specs(content, lang_name))
    reader = pass_reader("coverage_import_mapping_resolve")
    seen: set[str] = set()
    for spec in specs:
        if not spec or spec in seen:
            continue
        seen.add(spec)

        resolved = _resolve_import(
            spec, test_path, production_files, lang_name, read_text_fn=reader
        )
        if resolved:
            tested.add(resolved)
            tested |= _resolve_barrel_reexports(
                resolved, production_files, lang_name, read_text_fn=reader
            )
            continue

        if not getattr(mod, "ALLOW_MODULE_NAME_FALLBACK", True):
            continue

        cleaned = spec.lstrip("./").replace("/", ".")
        parts = cleaned.split(".")
        for i in range(len(parts), 0, -1):
            candidate = ".".join(parts[:i])
            if candidate in prod_by_module:
                resolved = prod_by_module[candidate]
                tested.add(resolved)
                tested |= _resolve_barrel_reexports(
                    resolved,
                    production_files,
                    lang_name,
                    read_text_fn=reader,
                )
                break

    return tested


__all__ = [
    "_discover_additional_test_mapping_files",
    "_extract_dynamic_literal_specs",
    "_infer_lang_name",
    "_load_lang_test_coverage_module",
    "_parse_test_imports",
    "_resolve_barrel_reexports",
]
