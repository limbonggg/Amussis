"""ECMAScript (JavaScript/TypeScript) unused-import detection.

Binding-aware unused import detection for ``javascript``/``tsx`` grammars.
Split from ``unused_imports``; the generic detection path stays in the
facade module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..imports.cache import get_or_parse_tree
from .query_helpers import (
    _make_query,
    _node_text,
    _run_query,
    _unwrap_node,
)

if TYPE_CHECKING:
    from ..types import TreeSitterLangSpec

_ECMASCRIPT_IMPORT_NODE_TYPE = "import_statement"

_ECMASCRIPT_REFERENCE_NODE_TYPES = frozenset({
    "identifier",
    "jsx_identifier",
    "type_identifier",
    "shorthand_property_identifier",
})

_ECMASCRIPT_ASSIGNMENT_PATTERN_NODE_TYPES = frozenset({
    "assignment_pattern",
    "object_assignment_pattern",
    "array_assignment_pattern",
})

_ECMASCRIPT_DECLARATION_NAME_NODE_TYPES = frozenset({
    "function_declaration",
    "class_declaration",
    "type_alias_declaration",
    "interface_declaration",
    "enum_declaration",
})


def _detect_unused_imports_ecmascript(
    file_list: list[str],
    spec: TreeSitterLangSpec,
    parser,
    language,
) -> tuple[list[dict], int]:
    """Binding-aware unused import detection for JavaScript/TypeScript (JSX/TSX).

    Emits one entry per unused imported local binding:
    {file, line, name, symbol}

    Side-effect-only imports (e.g. `import "x"`) are ignored. Returns
    ``(entries, checked)`` with the same population contract as
    :func:`detect_unused_imports`.
    """
    query = _make_query(language, f"({_ECMASCRIPT_IMPORT_NODE_TYPE}) @import")
    entries: list[dict] = []
    checked = 0

    for filepath in file_list:
        cached = get_or_parse_tree(filepath, parser, spec.grammar)
        if cached is None:
            continue
        source, tree = cached
        checked += 1

        if b"\x00" in source:
            source = source.replace(b"\x00", b" ")
            tree = parser.parse(source)

        if getattr(tree.root_node, "has_error", False):
            continue

        matches = _run_query(query, tree.root_node)
        if not matches:
            continue

        referenced = _collect_ecmascript_references(tree.root_node)
        entries.extend(_ecmascript_unused_entries(filepath, matches, referenced))

    return entries, checked


def _ecmascript_unused_entries(
    filepath: str,
    matches,
    referenced: set[str],
) -> list[dict]:
    entries: list[dict] = []
    for _pattern_idx, captures in matches:
        import_node = _unwrap_node(captures.get("import"))
        if not import_node:
            continue

        bindings = _extract_ecmascript_import_bindings(import_node)
        if not bindings:
            continue

        line = import_node.start_point[0] + 1
        for symbol in bindings:
            if symbol not in referenced:
                entries.append({
                    "file": filepath,
                    "line": line,
                    "name": symbol,
                    "symbol": symbol,
                })
    return entries


def _extract_ecmascript_import_bindings(import_node) -> list[str]:
    """Extract local binding names from an ECMAScript import_statement node."""
    import_clause = None
    for child in import_node.named_children:
        if child.type == "import_clause":
            import_clause = child
            break
    if import_clause is None:
        return []

    bindings: list[str] = []
    seen: set[str] = set()

    def add(name: str | None) -> None:
        if not name or name in seen:
            return
        seen.add(name)
        bindings.append(name)

    for child in import_clause.named_children:
        if child.type == "identifier":
            add(_node_text(child))
            continue

        if child.type == "namespace_import":
            for grand in child.named_children:
                if grand.type == "identifier":
                    add(_node_text(grand))
                    break
            continue

        if child.type == "named_imports":
            for spec in child.named_children:
                if spec.type != "import_specifier":
                    continue
                alias = spec.child_by_field_name("alias")
                name = spec.child_by_field_name("name")
                add(_node_text(alias) if alias is not None else _node_text(name))
            continue

    return bindings


def _is_ecmascript_reference(node) -> bool:
    if node.type not in _ECMASCRIPT_REFERENCE_NODE_TYPES:
        return False
    if _has_ancestor_type(node, {_ECMASCRIPT_IMPORT_NODE_TYPE}):
        return False
    return not _is_ecmascript_declaration_occurrence(node)


def _collect_ecmascript_references(root_node) -> set[str]:
    """Collect identifier-like references outside ECMAScript import statements."""
    referenced: set[str] = set()
    stack = [root_node]

    while stack:
        node = stack.pop()
        if _is_ecmascript_reference(node):
            text = _node_text(node)
            if text:
                referenced.add(text)

        for child in reversed(node.named_children):
            stack.append(child)

    return referenced


def _has_ancestor_type(node, ancestor_types: set[str]) -> bool:
    parent = node.parent
    while parent is not None:
        if parent.type in ancestor_types:
            return True
        parent = parent.parent
    return False


def _is_ecmascript_declaration_occurrence(node) -> bool:
    """Return True when `node` appears in a declaration/binding position.

    This prevents counting declarations as references (e.g. destructuring patterns,
    parameter names, catch parameters, type names).

    Not a full scope resolver; it is a conservative structural filter.
    """
    if _is_within_assignment_pattern_right(node):
        return False

    cur = node
    while cur is not None:
        if cur.type == "variable_declarator":
            name = cur.child_by_field_name("name")
            if name is not None and _is_descendant(name, node):
                return True

        if cur.type in ("required_parameter", "optional_parameter"):
            pattern = cur.child_by_field_name("pattern")
            if pattern is not None and _is_descendant(pattern, node):
                return True

        if cur.type == "formal_parameters":
            param_root = _direct_child_under(cur, node)
            if param_root is not None:
                if param_root.type not in ("required_parameter", "optional_parameter"):
                    if _is_param_binding_occurrence(param_root, node):
                        return True

        if cur.type == "catch_clause":
            param = cur.child_by_field_name("parameter")
            if param is not None and _is_descendant(param, node):
                return True

        if cur.type in _ECMASCRIPT_DECLARATION_NAME_NODE_TYPES:
            name = cur.child_by_field_name("name")
            if name is not None and _is_descendant(name, node):
                return True

        if cur.type == "for_in_statement":
            left = cur.child_by_field_name("left")
            if left is not None and _is_descendant(left, node):
                prev = left.prev_sibling
                if prev is not None and prev.type in ("const", "let", "var"):
                    return True

        cur = cur.parent

    return False


def _is_within_assignment_pattern_right(node) -> bool:
    """Return True if node appears within the `right` field of an assignment pattern."""
    cur = node
    while cur is not None:
        parent = cur.parent
        if parent is None:
            return False
        if parent.type in _ECMASCRIPT_ASSIGNMENT_PATTERN_NODE_TYPES:
            right = parent.child_by_field_name("right")
            if right is not None and _is_descendant(right, node):
                return True
        cur = parent
    return False


def _is_descendant(ancestor, node) -> bool:
    cur = node
    while cur is not None:
        if cur == ancestor:
            return True
        cur = cur.parent
    return False


def _direct_child_under(ancestor, node):
    """Return the direct child of `ancestor` that contains `node`, if any."""
    cur = node
    while cur is not None and cur.parent is not None and cur.parent != ancestor:
        cur = cur.parent
    if cur is not None and cur.parent == ancestor:
        return cur
    return None


def _is_param_binding_occurrence(param_root, node) -> bool:
    """Return True if `node` is part of the parameter binding pattern.

    `param_root` is the direct child of `formal_parameters` that contains `node`.
    """
    if _is_within_assignment_pattern_right(node):
        return False

    if param_root.type in ("identifier", "rest_pattern"):
        return True

    if param_root.type == "assignment_pattern":
        left = param_root.child_by_field_name("left")
        if left is not None and _is_descendant(left, node):
            return True
        return False

    if param_root.type in ("object_pattern", "array_pattern", "pair_pattern"):
        return True

    return False
