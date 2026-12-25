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


def _collect_typed_dict_defs(
    tree: ast.Module, accumulator: dict[str, set[str]]
) -> None:
    """Collect TypedDict class definitions from a single file's AST."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        is_typed_dict = any(
            (isinstance(base, ast.Name) and base.id == "TypedDict")
            or (isinstance(base, ast.Attribute) and base.attr == "TypedDict")
            for base in node.bases
        )
        if not is_typed_dict:
            continue
        fields: set[str] = set()
        for child in node.body:
            if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                fields.add(child.target.id)
        if fields:
            accumulator[node.name] = fields


def _collect_enum_defs(
    parsed_trees: dict[str, ast.Module],
) -> dict[tuple[str, str], dict]:
    """Find StrEnum/IntEnum/Enum class defs."""
    enum_bases = {"StrEnum", "IntEnum", "Enum"}
    result: dict[tuple[str, str], dict] = {}
    for filepath, tree in parsed_trees.items():
        rpath = rel_to_project(filepath)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            is_enum = any(
                (isinstance(base, ast.Name) and base.id in enum_bases)
                or (isinstance(base, ast.Attribute) and base.attr in enum_bases)
                for base in node.bases
            )
            if not is_enum:
                continue
            members: dict[str, object] = {}
            for child in node.body:
                if isinstance(child, ast.Assign):
                    for target in child.targets:
                        if isinstance(target, ast.Name) and isinstance(
                            child.value, ast.Constant
                        ):
                            members[target.id] = child.value.value
            if members:
                result[(rpath, node.name)] = {"file": rpath, "members": members}
    return result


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
            field_count = sum(1 for child in node.body if isinstance(child, ast.AnnAssign))
            entry = {"name": node.name, "file": rpath, "field_count": field_count}

            if any(
                (isinstance(base, ast.Name) and base.id == "TypedDict")
                or (isinstance(base, ast.Attribute) and base.attr == "TypedDict")
                for base in node.bases
            ):
                strategies["TypedDict"].append(entry)
                continue

            if any(
                (isinstance(base, ast.Name) and base.id == "NamedTuple")
                or (isinstance(base, ast.Attribute) and base.attr == "NamedTuple")
                for base in node.bases
            ):
                strategies["NamedTuple"].append(entry)
                continue

            for decorator in node.decorator_list:
                is_dataclass = False
                is_frozen = False
                if isinstance(decorator, ast.Name) and decorator.id == "dataclass":
                    is_dataclass = True
                elif isinstance(decorator, ast.Attribute) and decorator.attr == "dataclass":
                    is_dataclass = True
                elif isinstance(decorator, ast.Call):
                    func = decorator.func
                    if (isinstance(func, ast.Name) and func.id == "dataclass") or (
                        isinstance(func, ast.Attribute) and func.attr == "dataclass"
                    ):
                        is_dataclass = True
                        for kw in decorator.keywords:
                            if (
                                kw.arg == "frozen"
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is True
                            ):
                                is_frozen = True
                if is_dataclass:
                    key = "frozen_dataclass" if is_frozen else "dataclass"
                    strategies[key].append(entry)
                    break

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
    if not (isinstance(annotation.value, ast.Name) and annotation.value.id == "dict"):
        return False
    sl = annotation.slice
    if isinstance(sl, ast.Tuple) and len(sl.elts) == 2:
        first, second = sl.elts
        if isinstance(first, ast.Name) and first.id == "str":
            if isinstance(second, ast.Name) and second.id == "Any":
                return True
    return False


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
