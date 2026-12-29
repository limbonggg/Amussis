"""Declaration-only Dart extraction for signature analysis.

The general Dart extractor also supplies callback bodies to other detectors.
Keep that input unchanged: signature analysis needs actual declared names and
formal parameters, rather than the names and arguments of enclosing calls.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import resolve_path
from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.types import SignatureExtractionUnavailable
from amussis.languages._framework.treesitter import PARSE_INIT_ERRORS
from amussis.languages._framework.treesitter.imports.cache import get_or_parse_tree
from amussis.languages.dart.extractors import find_dart_files

_SIGNATURE_TYPES = {
    "function_signature",
    "constructor_signature",
    "constant_constructor_signature",
    "factory_constructor_signature",
    "setter_signature",
}
_COMMENTS = {"comment", "documentation_comment"}


def _get_parser():
    try:
        from tree_sitter_language_pack import get_parser

        return get_parser("dart")
    except PARSE_INIT_ERRORS as error:
        raise SignatureExtractionUnavailable(
            "Dart signature analysis requires an available tree-sitter Dart grammar."
        ) from error


def _declaration_name(signature) -> str | None:
    if signature.type == "function_signature" or signature.type == "setter_signature":
        name = signature.child_by_field_name("name")
        if name is None:
            name = next(
                (
                    child
                    for child in signature.named_children
                    if child.type == "identifier"
                ),
                None,
            )
        return name.text.decode() if name is not None else None
    identifiers = [
        child.text.decode()
        for child in signature.named_children
        if child.type == "identifier"
    ]
    return ".".join(identifiers) if identifiers else None


def _parameter_name(parameter) -> str | None:
    name = parameter.child_by_field_name("name")
    if name is not None:
        return name.text.decode()
    for child in parameter.named_children:
        if child.type == "identifier":
            return child.text.decode()
        if child.type in {"constructor_param", "super_formal_parameter"}:
            identifiers = [
                item for item in child.named_children if item.type == "identifier"
            ]
            if identifiers:
                return identifiers[-1].text.decode()
    return None


def _parameter_names(signature) -> list[str]:
    parameters = signature.child_by_field_name("parameters")
    if parameters is None:
        parameters = next(
            (
                child
                for child in signature.named_children
                if child.type == "formal_parameter_list"
            ),
            None,
        )
    names: list[str] = []
    if parameters is None:
        return names

    def visit(container):
        for child in container.named_children:
            if child.type == "formal_parameter":
                name = _parameter_name(child)
                if name is not None:
                    names.append(name)
            elif child.type == "optional_formal_parameters":
                visit(child)

    visit(parameters)
    return names


def _declarations(root):
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "ERROR":
            continue
        if node.type in _SIGNATURE_TYPES and not node.has_error:
            yield node
        pending.extend(reversed(node.named_children))


def _signature_declaration_body(signature):
    declaration = signature
    if signature.parent.type == "method_signature":
        declaration = signature.parent
    body = declaration.next_named_sibling
    while body is not None and body.type in _COMMENTS:
        body = body.next_named_sibling
    if body is None or body.type != "function_body":
        return None
    return declaration, body


@dataclass(frozen=True)
class _SignatureSite:
    name: str
    absolute: str
    declaration: Any
    body: Any
    signature: Any
    source: bytes


def _signature_function_info(site: _SignatureSite) -> FunctionInfo:
    line = site.declaration.start_point[0] + 1
    end_line = site.body.end_point[0] + 1
    return FunctionInfo(
        name=site.name,
        file=site.absolute,
        line=line,
        end_line=end_line,
        loc=end_line - line + 1,
        body=site.source[
            site.declaration.start_byte : site.body.end_byte
        ].decode(errors="replace"),
        params=_parameter_names(site.signature),
    )


def _file_signature_functions(filepath: str, parser) -> list[FunctionInfo]:
    absolute = resolve_path(filepath)
    cached = get_or_parse_tree(absolute, parser, "dart")
    if cached is None:
        return []
    source, tree = cached
    functions: list[FunctionInfo] = []
    for signature in _declarations(tree.root_node):
        name = _declaration_name(signature)
        if name is None:
            continue
        found = _signature_declaration_body(signature)
        if found is None:
            continue
        declaration, body = found
        functions.append(
            _signature_function_info(
                _SignatureSite(
                    name=name,
                    absolute=absolute,
                    declaration=declaration,
                    body=body,
                    signature=signature,
                    source=source,
                )
            )
        )
    return functions


def extract_signature_functions(path: Path) -> list[FunctionInfo]:
    """Extract implemented declarations, excluding expressions and callbacks.

    Missing parser support is explicit and never falls back to call-derived
    signatures. The phase records that failure as reduced detector coverage.
    """
    parser = _get_parser()
    functions: list[FunctionInfo] = []
    for filepath in find_dart_files(path):
        functions.extend(_file_signature_functions(filepath, parser))
    return functions
