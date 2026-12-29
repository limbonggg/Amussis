"""AST-level helpers for mutable-state detection."""

from __future__ import annotations

import ast
import re

from amussis.languages.python._ast_cache import FUNCTION_NODES, walk_nodes

_MUTABLE_INIT = (ast.List, ast.Dict, ast.Set)
_MUTABLE_CALL_NAMES = {"set", "list", "dict", "defaultdict", "OrderedDict", "Counter"}

_MUTATING_METHODS = {
    "append",
    "extend",
    "insert",
    "pop",
    "remove",
    "clear",
    "update",
    "setdefault",
    "add",
    "discard",
}


def _is_mutable_init(value: ast.AST) -> bool:
    """Check if an AST value is a mutable initializer ([], {}, set(), etc.)."""
    if isinstance(value, _MUTABLE_INIT):
        return True
    if isinstance(value, ast.Call):
        func = value.func
        if isinstance(func, ast.Name) and func.id in _MUTABLE_CALL_NAMES:
            return True
        if isinstance(func, ast.Attribute) and func.attr in _MUTABLE_CALL_NAMES:
            return True
    if isinstance(value, ast.Constant) and value.value is None:
        return True
    return False


def _is_upper_case(name: str) -> bool:
    """Check if a name is UPPER_CASE (constant convention)."""
    return bool(re.match(r"^_?[A-Z][A-Z0-9_]+$", name))


def _is_optional_name(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "Optional"
    if isinstance(node, ast.Attribute):
        return node.attr == "Optional"
    return False


def _is_none_constant(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _is_optional_annotation(ann: ast.AST) -> bool:
    """Check if an annotation looks like Optional[...]."""
    if isinstance(ann, ast.Subscript) and _is_optional_name(ann.value):
        return True
    if not (isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr)):
        return False
    return _is_none_constant(ann.right) or _is_none_constant(ann.left)


def _is_upper_constant(name: str, value: ast.AST) -> bool:
    return _is_upper_case(name) and isinstance(value, ast.Constant)


def _record_assign_targets(stmt: ast.Assign, mutables: dict[str, int]) -> None:
    for target in stmt.targets:
        if not isinstance(target, ast.Name) or not _is_mutable_init(stmt.value):
            continue
        if _is_upper_constant(target.id, stmt.value):
            continue
        mutables[target.id] = stmt.lineno


def _record_ann_assign(stmt: ast.AnnAssign, mutables: dict[str, int]) -> None:
    if not isinstance(stmt.target, ast.Name):
        return
    name = stmt.target.id
    if stmt.value is not None and _is_mutable_init(stmt.value):
        if not _is_upper_constant(name, stmt.value):
            mutables[name] = stmt.lineno
        return
    if _is_optional_annotation(stmt.annotation) and not _is_upper_case(name):
        mutables[name] = stmt.lineno


def _collect_module_level_mutables(tree: ast.Module) -> dict[str, int]:
    """Collect module-level names initialized to mutable values.

    UPPER_CASE names with truly immutable values (strings, ints, tuples,
    frozensets) are already filtered out by ``_is_mutable_init()``.
    UPPER_CASE mutable containers (``REGISTRY = {}``, ``ITEMS = []``) are
    included - they represent runtime-mutated registries, not constants.
    """
    mutables: dict[str, int] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            _record_assign_targets(stmt, mutables)
        elif isinstance(stmt, ast.AnnAssign):
            _record_ann_assign(stmt, mutables)
    return mutables


def _is_local_mutable_ref(
    name: str, mutables: dict[str, int], param_names: set[str]
) -> bool:
    return name in mutables and name not in param_names


def _is_global_mutable_name(
    name: str,
    mutables: dict[str, int],
    param_names: set[str],
    global_names: set[str],
) -> bool:
    return (
        name in mutables and name not in param_names and name in global_names
    )


def _assign_target_mutation_name(
    target: ast.expr,
    mutables: dict[str, int],
    param_names: set[str],
    global_names: set[str],
) -> str | None:
    if isinstance(target, ast.Name):
        if _is_global_mutable_name(target.id, mutables, param_names, global_names):
            return target.id
        return None
    if isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
        name = target.value.id
        if _is_local_mutable_ref(name, mutables, param_names):
            return name
    return None


def _augassign_mutation_name(
    child: ast.AugAssign,
    mutables: dict[str, int],
    param_names: set[str],
    global_names: set[str],
) -> str | None:
    if not isinstance(child.target, ast.Name):
        return None
    name = child.target.id
    if _is_global_mutable_name(name, mutables, param_names, global_names):
        return name
    return None


def _call_mutation_name(
    child: ast.Call,
    mutables: dict[str, int],
    param_names: set[str],
) -> str | None:
    func = child.func
    if not isinstance(func, ast.Attribute):
        return None
    if func.attr not in _MUTATING_METHODS or not isinstance(func.value, ast.Name):
        return None
    name = func.value.id
    if _is_local_mutable_ref(name, mutables, param_names):
        return name
    return None


def _maybe_name(name: str | None) -> list[str]:
    return [] if name is None else [name]


def _node_mutation_names(
    child: ast.AST,
    mutables: dict[str, int],
    param_names: set[str],
    global_names: set[str],
) -> list[str]:
    if isinstance(child, ast.Assign):
        names: list[str] = []
        for target in child.targets:
            name = _assign_target_mutation_name(
                target, mutables, param_names, global_names
            )
            if name is not None:
                names.append(name)
        return names
    if isinstance(child, ast.AugAssign):
        return _maybe_name(
            _augassign_mutation_name(child, mutables, param_names, global_names)
        )
    if isinstance(child, ast.Call):
        return _maybe_name(_call_mutation_name(child, mutables, param_names))
    return []


def _function_param_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names = {
        a.arg for a in node.args.args + node.args.posonlyargs + node.args.kwonlyargs
    }
    if node.args.vararg is not None:
        names.add(node.args.vararg.arg)
    if node.args.kwarg is not None:
        names.add(node.args.kwarg.arg)
    return names


def _function_global_names(children: tuple[ast.AST, ...]) -> set[str]:
    global_names: set[str] = set()
    for child in children:
        if isinstance(child, ast.Global):
            global_names.update(child.names)
    return global_names


def _collect_function_mutations(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    mutables: dict[str, int],
    mutations: dict[str, list[int]],
) -> None:
    param_names = _function_param_names(node)
    children = walk_nodes(node)
    global_names = _function_global_names(children)
    for child in children:
        for name in _node_mutation_names(
            child, mutables, param_names, global_names
        ):
            mutations.setdefault(name, []).append(child.lineno)


def _find_mutations_in_functions(
    tree: ast.Module, mutables: dict[str, int]
) -> dict[str, list[int]]:
    """Find functions that reassign or mutate module-level mutable names.

    Returns {name: [line numbers where mutation occurs]}.

    Bare assignments (name = x) and augmented assignments (name += x) only count
    as mutations when the function has an explicit `global name` declaration -
    without it, Python creates a local variable. Subscript assignments (name[k] = v)
    and method calls (name.append(x)) don't need `global` because they operate on
    the object reference, not rebind the name.
    """
    mutations: dict[str, list[int]] = {}
    for node in walk_nodes(tree):
        if not isinstance(node, FUNCTION_NODES):
            continue
        _collect_function_mutations(node, mutables, mutations)
    return mutations


def _detect_in_module(filepath: str, tree: ast.Module, entries: list[dict]) -> None:
    """Detect global mutable config patterns in a single module."""
    mutables = _collect_module_level_mutables(tree)
    if not mutables:
        return

    mutations = _find_mutations_in_functions(tree, mutables)
    if not mutations:
        return

    for name, mutation_lines in mutations.items():
        defn_line = mutables[name]
        entries.append(
            {
                "file": filepath,
                "name": name,
                "line": defn_line,
                "mutation_lines": mutation_lines[:5],
                "mutation_count": len(mutation_lines),
                "confidence": "medium",
                "summary": (
                    f"Module-level mutable '{name}' (line {defn_line}) "
                    f"modified from {len(mutation_lines)} site(s)"
                ),
            }
        )


__all__ = [
    "_collect_module_level_mutables",
    "_detect_in_module",
    "_find_mutations_in_functions",
    "_is_mutable_init",
    "_is_optional_annotation",
    "_is_upper_case",
]
