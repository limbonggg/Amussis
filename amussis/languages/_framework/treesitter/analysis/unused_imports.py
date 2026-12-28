"""Tree-sitter based unused import detection.

Cross-references parsed import statements against file body to find
imports whose names don't appear elsewhere in the file.
"""

from __future__ import annotations

import logging
import os
import re
from typing import TYPE_CHECKING, Any

from ..imports.cache import get_or_parse_tree
from .extractors import (
    _get_parser,
    _make_query,
    _node_text,
    _require_parser,
    _run_query,
    _unwrap_node,
)
from .kotlin_imports import collect_implicit_references
from .unused_imports_bash import _bash_sourced_symbols
from .unused_imports_ecmascript import _detect_unused_imports_ecmascript
from .unused_imports_helpers import (
    _grouped_import_segment,
    _import_candidates,
    _namespace_tail,
    _remaining_source,
    _strip_import_extension,
    _strip_path_segments,
    _word_in_text,
)

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

logger = logging.getLogger(__name__)

# Grammars whose imports do not bind a name the file spells. Dart imports a
# whole library (the URI names a file, not a symbol) and extension members
# apply implicitly, so usage cannot be decided from the importing file alone.
UNSUPPORTED_UNUSED_IMPORT_GRAMMARS = frozenset({"dart"})


def unused_imports_supported(spec: TreeSitterLangSpec) -> bool:
    """Return True when unused-import detection can decide usage for ``spec``."""
    return bool(spec.import_query) and (
        spec.grammar not in UNSUPPORTED_UNUSED_IMPORT_GRAMMARS
    )


def _is_implicitly_used(name: str, body: str, spec: TreeSitterLangSpec) -> bool:
    """Return True if ``name`` is resolved by language convention rather than by name.

    Some languages resolve imports through syntax that never spells the imported
    symbol out — Kotlin's property delegation (``var x by remember { ... }``) requires
    ``getValue``/``setValue`` imports, and destructuring requires ``componentN``.
    A plain identifier search reports those as unused, and removing them breaks the
    build. ``spec.implicit_import_uses`` declares those conventions per language.
    """
    implicit_uses = getattr(spec, "implicit_import_uses", ())
    legacy_implicit_names = getattr(spec, "implicit_import_names", ())
    covered_by_patterns = any(
        re.search(name_pattern, name) for name_pattern, _body_pattern in implicit_uses
    )
    if (
        legacy_implicit_names
        and name in legacy_implicit_names
        and not covered_by_patterns
    ):
        return True
    for name_pattern, body_pattern in implicit_uses:
        if re.search(name_pattern, name) and re.search(body_pattern, body):
            return True
    return False


def _unused_grouped_names(
    grouped_names: list[str], rest: str, spec: TreeSitterLangSpec
) -> list[str]:
    return [
        name
        for name in grouped_names
        if not _word_in_text(name, rest)
        and not _is_implicitly_used(name, rest, spec)
    ]


def _match_import_path(captures: dict) -> tuple[Any, str] | None:
    import_node = _unwrap_node(captures.get("import"))
    path_node = _unwrap_node(captures.get("path"))
    if not import_node or not path_node:
        return None
    raw_path = _node_text(path_node).strip("\"'`")
    if not raw_path:
        return None
    return import_node, raw_path


def _apply_import_binding(
    import_node: Any, spec: TreeSitterLangSpec
) -> tuple[Any, str | None] | None:
    if spec.grammar == "go" and _is_go_blank_or_dot_import(import_node):
        return None
    import_binding = getattr(spec, "import_binding", None)
    if import_binding is None:
        return import_node, None
    binding = import_binding(import_node)
    if binding is None:
        return None
    return binding.statement, binding.name


def _resolve_import_name(
    *,
    raw_path: str,
    import_node: Any,
    binding_name: str | None,
    alias_name: str | None,
    spec: TreeSitterLangSpec,
) -> str | None:
    if alias_name is None and spec.grammar == "go":
        return _extract_go_package_name(raw_path)
    return binding_name or alias_name or _extract_import_name(raw_path)


def _bash_import_is_used(
    *,
    raw_path: str,
    filepath: str,
    spec: TreeSitterLangSpec,
    parser: Any,
    language: Any,
    sourced_symbol_cache: dict[str, frozenset[str]],
    scan_path: str | os.PathLike[str] | None,
    rest: str,
) -> bool:
    if spec.grammar != "bash":
        return False
    symbols = _bash_sourced_symbols(
        raw_path,
        filepath,
        spec,
        parser,
        language,
        sourced_symbol_cache,
        scan_path=scan_path,
    )
    return any(_word_in_text(symbol, rest) for symbol in symbols)


def _import_is_unused(
    candidates: list[str], rest: str, spec: TreeSitterLangSpec
) -> bool:
    if any(_word_in_text(candidate, rest) for candidate in candidates):
        return False
    return not any(_is_implicitly_used(candidate, rest, spec) for candidate in candidates)


def _regular_import_entry(
    *,
    filepath: str,
    line: int,
    raw_path: str,
    import_node: Any,
    binding_name: str | None,
    rest: str,
    spec: TreeSitterLangSpec,
    implicit_names: set[str],
    parser: Any,
    language: Any,
    sourced_symbol_cache: dict[str, frozenset[str]],
    scan_path: str | os.PathLike[str] | None,
) -> dict | None:
    alias_name = _extract_alias(import_node)
    name = _resolve_import_name(
        raw_path=raw_path,
        import_node=import_node,
        binding_name=binding_name,
        alias_name=alias_name,
        spec=spec,
    )
    if not name or name in implicit_names:
        return None
    candidates = _import_candidates(name, binding_name, alias_name, spec)
    if _bash_import_is_used(
        raw_path=raw_path,
        filepath=filepath,
        spec=spec,
        parser=parser,
        language=language,
        sourced_symbol_cache=sourced_symbol_cache,
        scan_path=scan_path,
        rest=rest,
    ):
        return None
    if not _import_is_unused(candidates, rest, spec):
        return None
    return {"file": filepath, "line": line, "name": name}


def _unused_entry_for_match(
    captures: dict,
    *,
    source: bytes,
    filepath: str,
    spec: TreeSitterLangSpec,
    implicit_names: set[str],
    parser: Any,
    language: Any,
    sourced_symbol_cache: dict[str, frozenset[str]],
    scan_path: str | os.PathLike[str] | None,
) -> dict | None:
    matched = _match_import_path(captures)
    if matched is None:
        return None
    import_node, raw_path = matched
    bound = _apply_import_binding(import_node, spec)
    if bound is None:
        return None
    import_node, binding_name = bound
    line = import_node.start_point[0] + 1
    rest = _remaining_source(source, import_node)
    if not binding_name:
        grouped_names = _extract_grouped_import_names(raw_path)
        if grouped_names:
            unused_names = _unused_grouped_names(grouped_names, rest, spec)
            if not unused_names:
                return None
            return {
                "file": filepath,
                "line": line,
                "name": ", ".join(unused_names),
            }
    return _regular_import_entry(
        filepath=filepath,
        line=line,
        raw_path=raw_path,
        import_node=import_node,
        binding_name=binding_name,
        rest=rest,
        spec=spec,
        implicit_names=implicit_names,
        parser=parser,
        language=language,
        sourced_symbol_cache=sourced_symbol_cache,
        scan_path=scan_path,
    )


def _unused_import_entries_in_file(
    filepath: str,
    query: Any,
    spec: TreeSitterLangSpec,
    parser: Any,
    language: Any,
    sourced_symbol_cache: dict[str, frozenset[str]],
    scan_path: str | os.PathLike[str] | None,
) -> list[dict] | None:
    cached = get_or_parse_tree(filepath, parser, spec.grammar)
    if cached is None:
        return None
    source, tree = cached
    matches = _run_query(query, tree.root_node)
    if not matches:
        return []
    implicit_names = (
        collect_implicit_references(tree.root_node)
        if spec.grammar == "kotlin"
        else set()
    )
    entries: list[dict] = []
    for _pattern_idx, captures in matches:
        entry = _unused_entry_for_match(
            captures,
            source=source,
            filepath=filepath,
            spec=spec,
            implicit_names=implicit_names,
            parser=parser,
            language=language,
            sourced_symbol_cache=sourced_symbol_cache,
            scan_path=scan_path,
        )
        if entry is not None:
            entries.append(entry)
    return entries


def detect_unused_imports(
    file_list: list[str],
    spec: TreeSitterLangSpec,
    *,
    scan_path: str | os.PathLike[str] | None = None,
) -> tuple[list[dict], int]:
    """Find imports whose names are not referenced elsewhere in the file.

    Returns ``(entries, checked)``: a list of {file, line, name} entries plus
    the number of files this analyzer actually parsed. The count travels with
    the findings because the phase publishes it as the ``unused`` detector's
    denominator; deriving it from ``len(file_list)`` would charge a clean check
    for every file the analyzer never looked at — an unreadable file, or a
    language it declines. Same population contract as
    :func:`~amussis.languages._framework.treesitter.analysis.cohesion.detect_responsibility_cohesion`.

    Raises :class:`GrammarUnavailable` when the grammar cannot be initialised:
    an empty list would read as "no unused imports" for files never parsed.
    """
    if not unused_imports_supported(spec):
        return [], 0

    parser, language = _require_parser(spec.grammar, _get_parser)

    if spec.grammar in ("javascript", "tsx"):
        return _detect_unused_imports_ecmascript(file_list, spec, parser, language)

    query = _make_query(language, spec.import_query)
    entries: list[dict] = []
    checked = 0
    sourced_symbol_cache: dict[str, frozenset[str]] = {}

    for filepath in file_list:
        file_entries = _unused_import_entries_in_file(
            filepath,
            query,
            spec,
            parser,
            language,
            sourced_symbol_cache,
            scan_path,
        )
        if file_entries is None:
            continue
        checked += 1
        entries.extend(file_entries)

    return entries, checked


def _extract_alias(import_node) -> str | None:
    """Extract alias name from import nodes.

    Handles two styles:
    - Go-style named imports where a ``package_identifier`` child precedes
      the path with no ``as`` keyword (e.g. ``alias "pkg/path"``).
    - ``as``-style aliases (Python ``import X as Y``, PHP ``use Foo as Bar``).

    Returns the alias text or None.
    """
    for i in range(import_node.child_count):
        child = import_node.children[i]
        if child.type == "package_identifier":
            return _node_text(child)

    found_as = False
    for child in _iter_children(import_node):
        text = _node_text(child)
        if text == "as":
            found_as = True
            continue
        if found_as and child.type in (
            "name", "identifier", "namespace_name", "type_identifier",
        ):
            return _node_text(child)
    return None


def _iter_children(node):
    """Recursively yield terminal-ish children relevant to alias extraction.

    Only descends into namespace_use_clause / import_clause nodes (the
    immediate import container) — avoids descending into unrelated subtrees.
    """
    for i in range(node.child_count):
        child = node.children[i]
        if child.child_count == 0:
            yield child
        elif child.type in (
            "namespace_use_clause", "import_clause",
            "namespace_alias", "as_pattern", "import_alias",
        ):
            yield from _iter_children(child)


def _extract_grouped_import_names(import_path: str) -> list[str] | None:
    """Extract individual names from a grouped/braced import.

    Examples:
        "crate::order::{ClobClient, place_order_typed}" -> ["ClobClient", "place_order_typed"]
        "std::collections::{HashMap, HashSet}" -> ["HashMap", "HashSet"]
        "crate::module::Foo" -> None  (not a grouped import)

    Handles ``self`` inside braces (e.g. ``{self, Foo}``) by skipping it —
    ``self`` is a module re-export and won't appear as an identifier elsewhere.
    Also handles aliases (e.g. ``{Foo as Bar}``) by extracting the alias.
    """
    brace_start = import_path.find("{")
    if brace_start == -1:
        return None
    brace_end = import_path.rfind("}")
    if brace_end == -1 or brace_end <= brace_start:
        return None
    inner = import_path[brace_start + 1 : brace_end]
    names: list[str] = []
    for segment in inner.split(","):
        parsed = _grouped_import_segment(segment)
        if parsed:
            names.append(parsed)
    return names or None


_GO_VALID_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_GO_MAJOR_VERSION_SEGMENT_RE = re.compile(r"^v[0-9]+$")
_GO_VERSIONED_SEGMENT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.v[0-9]+$")


def _is_go_blank_or_dot_import(import_node) -> bool:
    """Return True for Go blank (``_ "pkg"``) or dot (``. "pkg"``) imports.

    Blank imports exist purely for their ``init()`` side effects and are
    never "used" by design. Dot imports inject every exported name from the
    package directly into the file's scope with no qualifier, so there is
    no single identifier that could be searched for. Both must be excluded
    from unused-import reporting rather than guessed at.
    """
    for i in range(import_node.child_count):
        if import_node.children[i].type in ("blank_identifier", "dot"):
            return True
    return False


def _extract_go_package_name(import_path: str) -> str | None:
    """Best-effort derivation of a Go package's in-code identifier.

    Go's identifier is whatever the dependency declares in its ``package``
    clause, which frequently differs from the last import-path segment:

        "gopkg.in/yaml.v3"                          -> "yaml"
        "math/rand/v2"                              -> "rand"
        "github.com/go-playground/validator/v10"    -> "validator"
        "github.com/anthropics/anthropic-sdk-go"    -> None (unresolvable)

    Returns None when the identifier can't be confidently determined from
    the path alone. Callers must treat None as "do not report a finding" --
    a false negative here is far cheaper than a false positive.
    """
    segments = [s for s in import_path.split("/") if s]
    if not segments:
        return None

    candidate = segments[-1]

    if len(segments) > 1 and _GO_MAJOR_VERSION_SEGMENT_RE.match(candidate):
        candidate = segments[-2]

    versioned = _GO_VERSIONED_SEGMENT_RE.match(candidate)
    if versioned:
        candidate = versioned.group(1)

    if not _GO_VALID_IDENTIFIER_RE.match(candidate):
        return None

    return candidate


def _extract_import_name(import_path: str) -> str:
    """Extract the usable name from an import path.

    Examples:
        "fmt" -> "fmt"
        "./utils" -> "utils"
        "crate::module::Foo" -> "Foo"
        "com.example.MyClass" -> "MyClass"
        "MyApp::Model::User" -> "User"
        "Data.List" -> "List"
    """
    candidate = _strip_path_segments(import_path.strip())
    stripped = _strip_import_extension(candidate)
    if stripped is not None:
        return stripped
    return _namespace_tail(candidate)


__all__ = [
    "UNSUPPORTED_UNUSED_IMPORT_GRAMMARS",
    "detect_unused_imports",
    "unused_imports_supported",
]
