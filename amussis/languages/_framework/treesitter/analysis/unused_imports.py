"""Tree-sitter based unused import detection.

Cross-references parsed import statements against file body to find
imports whose names don't appear elsewhere in the file.
"""

from __future__ import annotations

import logging
import os
import re
from typing import TYPE_CHECKING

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
        cached = get_or_parse_tree(filepath, parser, spec.grammar)
        if cached is None:
            continue
        source, tree = cached
        checked += 1

        matches = _run_query(query, tree.root_node)
        if not matches:
            continue

        implicit_names = (
            collect_implicit_references(tree.root_node)
            if spec.grammar == "kotlin"
            else set()
        )
        for _pattern_idx, captures in matches:
            import_node = _unwrap_node(captures.get("import"))
            path_node = _unwrap_node(captures.get("path"))
            if not import_node or not path_node:
                continue

            raw_path = _node_text(path_node).strip("\"'`")
            if not raw_path:
                continue

            binding_name: str | None = None

            if spec.grammar == "go" and _is_go_blank_or_dot_import(import_node):
                continue

            import_binding = getattr(spec, "import_binding", None)
            if import_binding is not None:
                binding = import_binding(import_node)
                if binding is None:
                    continue
                binding_name = binding.name
                import_node = binding.statement

            import_start = import_node.start_byte
            import_end = import_node.end_byte

            rest = (source[:import_start] + source[import_end:]).decode(
                "utf-8", errors="replace"
            )

            grouped_names = (
                [] if binding_name else _extract_grouped_import_names(raw_path)
            )
            if grouped_names:
                unused_names = [
                    n for n in grouped_names
                    if not re.search(r'\b' + re.escape(n) + r'\b', rest)
                    and not _is_implicitly_used(n, rest, spec)
                ]
                if unused_names:
                    entries.append({
                        "file": filepath,
                        "line": import_node.start_point[0] + 1,
                        "name": ", ".join(unused_names),
                    })
                continue

            alias_name = _extract_alias(import_node)

            if alias_name is None and spec.grammar == "go":
                name = _extract_go_package_name(raw_path)
            else:
                name = binding_name or alias_name or _extract_import_name(raw_path)
            if not name or name in implicit_names:
                continue

            candidates = [name]
            candidate_set = {name}
            if binding_name is None and alias_name is None:
                variants = getattr(spec, "import_name_variants", None)
                if variants is not None:
                    for variant in variants(name):
                        if variant and variant not in candidate_set:
                            candidate_set.add(variant)
                            candidates.append(variant)

            if spec.grammar == "bash":
                symbols = _bash_sourced_symbols(
                    raw_path, filepath, spec, parser, language,
                    sourced_symbol_cache,
                    scan_path=scan_path,
                )
                if any(
                    re.search(r'\b' + re.escape(symbol) + r'\b', rest)
                    for symbol in symbols
                ):
                    continue

            if (
                not any(
                    re.search(r'\b' + re.escape(c) + r'\b', rest)
                    for c in candidates
                )
                and not any(
                    _is_implicitly_used(c, rest, spec) for c in candidates
                )
            ):
                entries.append({
                    "file": filepath,
                    "line": import_node.start_point[0] + 1,
                    "name": name,
                })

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
        segment = segment.strip()
        if not segment or segment == "self":
            continue
        if " as " in segment:
            segment = segment.split(" as ", 1)[1].strip()
        if segment:
            names.append(segment)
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
    candidate = import_path.strip()
    for sep in ("/", "\\"):
        if sep in candidate:
            parts = [p for p in candidate.split(sep) if p]
            if parts:
                candidate = parts[-1]

    for ext in (".go", ".rs", ".rb", ".py", ".js", ".jsx", ".ts",
                ".tsx", ".java", ".kt", ".cs", ".fs", ".ml",
                ".ex", ".erl", ".hs", ".lua", ".luau", ".zig", ".pm",
                ".sh", ".pl", ".scala", ".swift", ".php",
                ".dart", ".mjs", ".cjs", ".h", ".hh", ".hpp"):
        if candidate.endswith(ext):
            return candidate[:-len(ext)]

    for sep in ("::", "."):
        if sep in candidate:
            parts = [p for p in candidate.split(sep) if p]
            if parts:
                return parts[-1]

    return candidate


__all__ = [
    "UNSUPPORTED_UNUSED_IMPORT_GRAMMARS",
    "detect_unused_imports",
    "unused_imports_supported",
]
