"""Syntax facts for conservative Kotlin dependency resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_TYPE_DECLARATIONS = {"class_declaration", "object_declaration", "type_alias"}


def node_text(node) -> str:
    return node.text.decode("utf-8", errors="replace").strip("`")


def qualified_name(node) -> str:
    return ".".join(node_text(child) for child in node.named_children)


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def declaration_names(node) -> list[str]:
    if node.type in _TYPE_DECLARATIONS | {"function_declaration", "type_parameter"}:
        names = [
            child
            for child in node.named_children
            if child.type in {"simple_identifier", "type_identifier"}
        ]
        return [node_text(names[0])] if names else []
    if node.type in {"variable_declaration", "parameter", "class_parameter"}:
        return [
            node_text(child)
            for child in node.named_children
            if child.type == "simple_identifier"
        ]
    return []


def _property_declaration_names(node) -> list[str]:
    names: list[str] = []
    for child in node.named_children:
        if child.type == "variable_declaration":
            names.extend(declaration_names(child))
        elif child.type == "multi_variable_declaration":
            for variable in child.named_children:
                names.extend(declaration_names(variable))
    return names


def top_level_names(node) -> list[str]:
    if node.type == "property_declaration":
        return _property_declaration_names(node)
    return declaration_names(node)


@dataclass
class KotlinFile:
    package: str = ""
    imports: list[tuple[str, str]] = field(default_factory=list)
    stars: list[str] = field(default_factory=list)
    declarations: dict[str, bool] = field(default_factory=dict)
    references: set[str] = field(default_factory=set)
    shadowed: set[str] = field(default_factory=set)


def _named_child(node, type_name: str):
    for child in node.named_children:
        if child.type == type_name:
            return child
    return None


def _record_package_header(facts: KotlinFile, node) -> None:
    identifier = _named_child(node, "identifier")
    if identifier is not None:
        facts.package = qualified_name(identifier)


def _import_local_name(path: str, header) -> str:
    alias = _named_child(header, "import_alias")
    if alias is None:
        return path.rsplit(".", 1)[-1]
    return node_text(alias.named_children[0])


def _record_import_header(facts: KotlinFile, header) -> None:
    identifier = _named_child(header, "identifier")
    if identifier is None:
        return
    path = qualified_name(identifier)
    if _named_child(header, "wildcard_import") is not None:
        facts.stars.append(path)
        return
    local = _import_local_name(path, header)
    facts.imports.append((path, local))
    facts.shadowed.add(local)


def _is_private_declaration(node) -> bool:
    modifiers = _named_child(node, "modifiers")
    if modifiers is None:
        return False
    for child in modifiers.named_children:
        if node_text(child) == "private":
            return True
    return False


def _record_top_level_declaration(facts: KotlinFile, node) -> None:
    if _is_private_declaration(node):
        return
    is_type = node.type in _TYPE_DECLARATIONS
    for name in top_level_names(node):
        facts.declarations[name] = is_type


def _record_user_type_reference(facts: KotlinFile, node) -> None:
    names = [child for child in node.named_children if child.type == "type_identifier"]
    if len(names) == 1:
        facts.references.add(node_text(names[0]))


def _record_call_reference(facts: KotlinFile, node) -> None:
    if not node.named_children:
        return
    callee = node.named_children[0]
    if callee.type == "simple_identifier":
        facts.references.add(node_text(callee))


def _record_references(facts: KotlinFile, top) -> None:
    for node in walk(top):
        facts.shadowed.update(declaration_names(node))
        if node.type == "user_type":
            _record_user_type_reference(facts, node)
        elif node.type == "call_expression":
            _record_call_reference(facts, node)


def parse_kotlin_file(root: Any) -> KotlinFile:
    facts = KotlinFile()
    for node in root.named_children:
        if node.type == "package_header":
            _record_package_header(facts, node)
        elif node.type == "import_list":
            for header in node.named_children:
                _record_import_header(facts, header)
        else:
            _record_top_level_declaration(facts, node)

    for top in root.named_children:
        if top.type in {"package_header", "import_list"}:
            continue
        _record_references(facts, top)
    return facts
