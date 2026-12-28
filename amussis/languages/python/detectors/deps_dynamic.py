"""Dynamic import discovery for Python dependency hints."""

from __future__ import annotations

import ast
import logging
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_py_files
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    parse_python_ast,
    walk_nodes,
)

from .deps_resolution import ResolutionCacheScope, resolve_python_import, try_resolve_path

logger = logging.getLogger(__name__)

_TUPLE_OR_LIST_NODES: tuple[type[ast.Tuple], type[ast.List]] = (ast.Tuple, ast.List)


def _string_literal(node: ast.AST) -> str | None:
    """Return a string constant without evaluating arbitrary source expressions."""

    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _import_module_aliases(node: ast.AST) -> set[str]:
    """Return local names bound to the importlib module by an ``import`` node."""

    if not isinstance(node, ast.Import):
        return set()
    return {
        alias.asname or alias.name.partition(".")[0]
        for alias in node.names
        if alias.name == "importlib" or alias.name.startswith("importlib.")
    }


def _import_module_function_aliases(node: ast.AST) -> set[str]:
    """Return local names bound to ``importlib.import_module`` by an import."""

    if not isinstance(node, ast.ImportFrom) or node.module != "importlib":
        return set()
    return {
        alias.asname or alias.name
        for alias in node.names
        if alias.name == "import_module"
    }


def _import_module_bindings(tree: ast.AST) -> tuple[set[str], set[str]]:
    """Return local names bound to the importlib module and import_module function."""

    module_bindings: set[str] = set()
    function_bindings: set[str] = set()
    for node in walk_nodes(tree):
        module_bindings.update(_import_module_aliases(node))
        function_bindings.update(_import_module_function_aliases(node))
    return module_bindings, function_bindings


def _is_import_module_call(
    node: ast.Call,
    *,
    module_bindings: set[str],
    function_bindings: set[str],
) -> bool:
    """Return whether *node* is a call through a known importlib binding."""

    func = node.func
    return bool(
        node.args
        and (
            (
                isinstance(func, ast.Attribute)
                and func.attr == "import_module"
                and isinstance(func.value, ast.Name)
                and func.value.id in module_bindings
            )
            or (isinstance(func, ast.Name) and func.id in function_bindings)
        )
    )


def _mapping_module_specs(value: ast.AST) -> set[str]:
    """Extract first tuple/list members from a static lazy-export mapping."""

    if not isinstance(value, ast.Dict):
        return set()

    module_specs: set[str] = set()
    for entry in value.values:
        if isinstance(entry, _TUPLE_OR_LIST_NODES) and entry.elts:
            spec = _string_literal(entry.elts[0])
        else:
            spec = _string_literal(entry)
        if spec:
            module_specs.add(spec)
    return module_specs


def _lazy_export_mappings(tree: ast.Module) -> dict[str, set[str]]:
    """Collect module-level literal mappings used by lazy package exports."""

    mappings: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
            value = node.value
        else:
            continue
        module_specs = _mapping_module_specs(value)
        if not module_specs:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                mappings[target.id] = module_specs
    return mappings


def _assignment_targets_and_value(
    node: ast.AST,
) -> tuple[list[ast.expr], ast.expr] | None:
    """Return the targets and value of a plain or annotated assignment."""

    if isinstance(node, ast.Assign):
        return node.targets, node.value
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return [node.target], node.value
    return None


def _mapping_subscript_name(
    value: ast.AST,
    mappings: dict[str, set[str]],
) -> str | None:
    """Return the mapping name when *value* subscripts a known literal mapping."""

    if (
        isinstance(value, ast.Subscript)
        and isinstance(value.value, ast.Name)
        and value.value.id in mappings
    ):
        return value.value.id
    return None


def _first_unpacked_name(target: ast.expr) -> str | None:
    """Return the first name unpacked from a tuple/list target, if any."""

    if not isinstance(target, _TUPLE_OR_LIST_NODES) or not target.elts:
        return None
    first = target.elts[0]
    return first.id if isinstance(first, ast.Name) else None


def _unpacked_mapping_binding(
    node: ast.AST,
    mappings: dict[str, set[str]],
) -> tuple[str, str] | None:
    """Return ``(local_name, mapping_name)`` for ``name, _ = MAPPING[...]``."""

    assignment = _assignment_targets_and_value(node)
    if assignment is None:
        return None
    targets, value = assignment
    mapping_name = _mapping_subscript_name(value, mappings)
    if mapping_name is None:
        return None
    for target in targets:
        local_name = _first_unpacked_name(target)
        if local_name is not None:
            return local_name, mapping_name
    return None


def _formatted_name(argument: ast.AST) -> str | None:
    """Return the name inside a simple f-string field, if any."""

    if (
        isinstance(argument, ast.FormattedValue)
        and isinstance(argument.value, ast.Name)
    ):
        return argument.value.id
    return None


def _lazy_export_variable(argument: ast.AST) -> str | None:
    """Return the selected module variable for ``f\"{__name__}.{module}\"``."""

    if not isinstance(argument, ast.JoinedStr) or len(argument.values) != 3:
        return None
    package, separator, module = argument.values
    if _formatted_name(package) != "__name__":
        return None
    if _string_literal(separator) != ".":
        return None
    return _formatted_name(module)


def _mapping_bindings(
    scope: ast.AST,
    mappings: dict[str, set[str]],
) -> dict[str, str]:
    """Map local names to the lazy-export mapping they unpack inside *scope*."""

    bindings: dict[str, str] = {}
    for node in walk_nodes(scope):
        binding = _unpacked_mapping_binding(node, mappings)
        if binding is not None:
            bindings[binding[0]] = binding[1]
    return bindings


def _resolved_mapping_specs(py_file: Path, module_specs: set[str]) -> set[str]:
    """Resolve each dotted module spec in *module_specs* beside *py_file*."""

    targets: set[str] = set()
    for module_spec in module_specs:
        candidate = py_file.parent.joinpath(*module_spec.split("."))
        resolved = try_resolve_path(candidate)
        if resolved:
            targets.add(resolved)
    return targets


def _lazy_export_scope_targets(
    scope: ast.AST,
    py_file: Path,
    mappings: dict[str, set[str]],
    *,
    module_bindings: set[str],
    function_bindings: set[str],
) -> set[str]:
    """Resolve mapping-selected modules imported inside one function scope."""

    bindings = _mapping_bindings(scope, mappings)
    if not bindings:
        return set()
    targets: set[str] = set()
    for node in walk_nodes(scope):
        if not isinstance(node, ast.Call):
            continue
        if not _is_import_module_call(
            node,
            module_bindings=module_bindings,
            function_bindings=function_bindings,
        ):
            continue
        module_variable = _lazy_export_variable(node.args[0])
        if module_variable is None:
            continue
        mapping_name = bindings.get(module_variable)
        if mapping_name is None:
            continue
        targets.update(_resolved_mapping_specs(py_file, mappings[mapping_name]))
    return targets


def _lazy_export_targets(
    tree: ast.Module,
    py_file: Path,
    *,
    module_bindings: set[str],
    function_bindings: set[str],
) -> set[str]:
    """Resolve child modules selected from literal package lazy-export mappings."""

    mappings = _lazy_export_mappings(tree)
    if not mappings:
        return set()

    targets: set[str] = set()
    for scope in walk_nodes(tree):
        if isinstance(scope, FUNCTION_NODES):
            targets.update(
                _lazy_export_scope_targets(
                    scope,
                    py_file,
                    mappings,
                    module_bindings=module_bindings,
                    function_bindings=function_bindings,
                )
            )
    return targets


def _is_explicit_legacy_module_alias(node: ast.Call) -> bool:
    """Recognize physical ``install_legacy_module_alias(__name__, target)`` wrappers."""

    func = node.func
    is_alias_installer = (
        isinstance(func, ast.Name) and func.id == "install_legacy_module_alias"
    ) or (
        isinstance(func, ast.Attribute) and func.attr == "install_legacy_module_alias"
    )
    return bool(
        is_alias_installer
        and len(node.args) >= 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "__name__"
        and _string_literal(node.args[1])
    )


def _read_dynamic_import_tree(py_file: Path) -> ast.Module | None:
    """Read and parse one Python file for the dynamic import scan."""

    content = read_python_source(str(py_file))
    if content is None:
        logger.debug(
            "Skipping unreadable file %s in dynamic import scan", py_file
        )
        return None
    try:
        return parse_python_ast(content, filename=str(py_file))
    except SyntaxError as exc:
        logger.debug(
            "Skipping unparseable file %s in dynamic import scan: %s",
            py_file,
            exc,
        )
        return None


def _has_explicit_legacy_module_alias(tree: ast.Module) -> bool:
    """Return whether *tree* registers a top-level physical legacy alias."""

    return any(
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and _is_explicit_legacy_module_alias(node.value)
        for node in tree.body
    )


def _dynamic_import_call_targets(
    tree: ast.Module,
    py_file: Path,
    path: Path,
    *,
    module_bindings: set[str],
    function_bindings: set[str],
) -> set[str]:
    """Resolve literal ``import_module(...)`` calls in *tree*."""

    targets: set[str] = set()
    for node in walk_nodes(tree):
        if not isinstance(node, ast.Call):
            continue
        if not _is_import_module_call(
            node,
            module_bindings=module_bindings,
            function_bindings=function_bindings,
        ):
            continue
        spec = _string_literal(node.args[0])
        if spec is None:
            continue
        resolved = resolve_python_import(spec, str(py_file), path)
        if resolved:
            targets.add(resolved)
        else:
            targets.add(spec)
    return targets


def find_python_dynamic_imports(path: Path, extensions: list[str]) -> set[str]:
    """Find module files entered through dynamic imports or explicit alias wrappers."""

    del extensions
    targets: set[str] = set()
    project_root = get_project_root()
    with ResolutionCacheScope():
        for filename in find_py_files(path):
            py_file = project_root / filename
            tree = _read_dynamic_import_tree(py_file)
            if tree is None:
                continue
            module_bindings, function_bindings = _import_module_bindings(tree)
            if _has_explicit_legacy_module_alias(tree):
                targets.add(str(py_file.resolve()))
            targets.update(
                _dynamic_import_call_targets(
                    tree,
                    py_file,
                    path,
                    module_bindings=module_bindings,
                    function_bindings=function_bindings,
                )
            )
            targets.update(
                _lazy_export_targets(
                    tree,
                    py_file,
                    module_bindings=module_bindings,
                    function_bindings=function_bindings,
                )
            )
    return targets


__all__ = ["find_python_dynamic_imports"]
