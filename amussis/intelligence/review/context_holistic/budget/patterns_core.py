"""AST helpers shared by the abstraction-economy pattern scanners.

The pattern modules and the compaction collector both read these pieces;
they live in one leaf module so neither side imports the other.
"""

from __future__ import annotations

import ast

from amussis.base.discovery.file_paths import rel_to_project

_VIOLATION_METHODS = frozenset({"get", "setdefault", "pop"})
_GENERIC_INT_VALUES: frozenset[object] = frozenset({0, 1, 2, 3, -1})
_EQUALITY_OPS: tuple[type[ast.AST], ...] = (ast.Eq, ast.NotEq)
_ENUM_BASES = frozenset({"StrEnum", "IntEnum", "Enum"})
_TYPED_DICT_BASES = frozenset({"TypedDict"})
_NAMED_TUPLE_BASES = frozenset({"NamedTuple"})


def _is_named(expr: ast.expr, name: str) -> bool:
    return isinstance(expr, ast.Name) and expr.id == name


def _base_matches(base: ast.expr, names: frozenset[str]) -> bool:
    if isinstance(base, ast.Name):
        return base.id in names
    if isinstance(base, ast.Attribute):
        return base.attr in names
    return False


def _class_has_base(node: ast.ClassDef, names: frozenset[str]) -> bool:
    return any(_base_matches(base, names) for base in node.bases)


def _typed_dict_fields(node: ast.ClassDef) -> set[str]:
    fields: set[str] = set()
    for child in node.body:
        if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
            fields.add(child.target.id)
    return fields


def _collect_typed_dict_defs(
    tree: ast.Module, accumulator: dict[str, set[str]]
) -> None:
    """Collect TypedDict class definitions from a single file's AST."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        if not _class_has_base(node, _TYPED_DICT_BASES):
            continue
        fields = _typed_dict_fields(node)
        if fields:
            accumulator[node.name] = fields


def _enum_members(node: ast.ClassDef) -> dict[str, object]:
    members: dict[str, object] = {}
    for child in node.body:
        if not isinstance(child, ast.Assign):
            continue
        if not isinstance(child.value, ast.Constant):
            continue
        for target in child.targets:
            if isinstance(target, ast.Name):
                members[target.id] = child.value.value
    return members


def _collect_enum_defs(
    parsed_trees: dict[str, ast.Module],
) -> dict[tuple[str, str], dict]:
    """Find StrEnum/IntEnum/Enum class defs."""
    result: dict[tuple[str, str], dict] = {}
    for filepath, tree in parsed_trees.items():
        rpath = rel_to_project(filepath)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            if not _class_has_base(node, _ENUM_BASES):
                continue
            members = _enum_members(node)
            if members:
                result[(rpath, node.name)] = {"file": rpath, "members": members}
    return result


def _class_field_count(node: ast.ClassDef) -> int:
    return sum(1 for child in node.body if isinstance(child, ast.AnnAssign))


def _has_frozen_keyword(call: ast.Call) -> bool:
    for kw in call.keywords:
        if (
            kw.arg == "frozen"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
        ):
            return True
    return False


def _is_dataclass_ref(expr: ast.expr) -> bool:
    if isinstance(expr, ast.Name):
        return expr.id == "dataclass"
    if isinstance(expr, ast.Attribute):
        return expr.attr == "dataclass"
    return False


def _dataclass_decorator_flags(decorators: list[ast.expr]) -> tuple[bool, bool]:
    for decorator in decorators:
        if isinstance(decorator, ast.Call):
            target = decorator.func
            is_frozen = _has_frozen_keyword(decorator)
        else:
            target = decorator
            is_frozen = False
        if _is_dataclass_ref(target):
            return True, is_frozen
    return False, False


def _type_strategy(node: ast.ClassDef) -> str | None:
    if _class_has_base(node, _TYPED_DICT_BASES):
        return "TypedDict"
    if _class_has_base(node, _NAMED_TUPLE_BASES):
        return "NamedTuple"
    is_dataclass, is_frozen = _dataclass_decorator_flags(node.decorator_list)
    if not is_dataclass:
        return None
    return "frozen_dataclass" if is_frozen else "dataclass"


def _census_type_strategies(
    parsed_trees: dict[str, ast.Module],
) -> dict[str, list[dict]]:
    """Count domain object definitions by strategy."""
    strategies: dict[str, list[dict]] = {
        "TypedDict": [],
        "dataclass": [],
        "frozen_dataclass": [],
        "NamedTuple": [],
    }
    for filepath, tree in parsed_trees.items():
        rpath = rel_to_project(filepath)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            strategy = _type_strategy(node)
            if strategy is None:
                continue
            strategies[strategy].append(
                {
                    "name": node.name,
                    "file": rpath,
                    "field_count": _class_field_count(node),
                }
            )
    return {name: items for name, items in strategies.items() if items}


def _annotation_name(annotation: ast.expr) -> str | None:
    if isinstance(annotation, ast.Name):
        return annotation.id
    if isinstance(annotation, ast.Attribute):
        return annotation.attr
    return None


def _first_string_arg(node: ast.Call) -> str | None:
    if not node.args:
        return None
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    return None


def _is_dict_str_any(annotation: ast.expr) -> bool:
    """Check if annotation is ``dict[str, Any]``."""
    if not isinstance(annotation, ast.Subscript):
        return False
    if not _is_named(annotation.value, "dict"):
        return False
    sl = annotation.slice
    if not isinstance(sl, ast.Tuple) or len(sl.elts) != 2:
        return False
    first, second = sl.elts
    return _is_named(first, "str") and _is_named(second, "Any")


def _guess_alternative(param_name: str, typed_dict_names: set[str]) -> str | None:
    """Guess a TypedDict alternative by matching param name fragments."""
    if len(param_name) < 4:
        return None
    lower = param_name.lower()
    matches: list[str] = []
    for td_name in sorted(typed_dict_names):
        if td_name.lower() in lower or lower in td_name.lower():
            matches.append(td_name)
    if len(matches) == 1:
        return matches[0]
    return None
