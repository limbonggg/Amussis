"""Shared import graph construction utilities for tree-sitter backends."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.discovery.file_paths import resolve_scan_file
from amussis.base.discovery.source import find_source_files, read_file_text

from ..analysis.extractors import _get_parser, _make_query, _run_query, _unwrap_node
from .cache import get_or_parse_tree
from .php_references import (
    PhpClassSymbols,
    add_php_class_reference_edges,
    collect_php_class_symbols,
)

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

logger = logging.getLogger(__name__)


_FRAMEWORK_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s+|\bimport\s*\(\s*|\bimport\s+|\brequire\s*\(\s*)"""
    r"""(?:type\s+)?['"]([^'"]+)['"]"""
)
"""Import-specifier extractor for framework files (.astro/.svelte/.vue).

These files interleave JS/TS with framework syntax the host grammar cannot
parse, so the specifier is read from raw text. It covers the same forms the
JS/TS import queries recognise: ``... from 'x'``, ``import 'x'``,
``import('x')`` and ``require('x')`` (``type`` qualifier allowed). Only the
specifier is matched; resolution and filtering happen per import, so a
construct this misses or misreads cannot abort the file."""


def _source_path(filepath: str) -> Path:
    """Resolve discovery keys against the project root without changing case."""
    return resolve_scan_file(filepath)


def _import_path(filepath: str, scan_path: Path) -> Path:
    """Resolve a resolver result using its scan-root-relative contract."""
    path = Path(filepath)
    if path.is_absolute():
        return path.resolve()
    return (scan_path / path).resolve()


def _path_identity(path: Path) -> str:
    """Return a comparison identity without changing the path used for I/O."""
    return os.path.normcase(str(path))


def _file_keys_by_path(file_paths_by_key: dict[str, Path]) -> dict[str, str]:
    file_keys_by_path: dict[str, str] = {}
    for filepath, resolved_path in file_paths_by_key.items():
        identity = _path_identity(resolved_path)
        previous_key = file_keys_by_path.get(identity)
        if previous_key is not None and previous_key != filepath:
            raise ValueError(
                "Tree-sitter dependency graph received duplicate paths "
                f"{previous_key!r} and {filepath!r} for {resolved_path}"
            )
        file_keys_by_path[identity] = filepath
    return file_keys_by_path


def _node_text(node) -> str:
    raw_text = node.text
    if isinstance(raw_text, bytes):
        return raw_text.decode("utf-8", errors="replace")
    return str(raw_text)


def _captured_import_text(captures) -> str | None:
    path_node = _unwrap_node(captures.get("path"))
    if not path_node:
        return None
    import_text = _node_text(path_node).strip("\"'`")
    prefix_node = _unwrap_node(captures.get("prefix"))
    if prefix_node is not None:
        prefix_text = _node_text(prefix_node).strip("\"'`")
        import_text = f"{prefix_text}\\{import_text}"
    return import_text


def _resolve_import_target(
    captures,
    source_path: Path,
    scan_path: Path,
    resolve_import: Callable[[str, str, str], str | None],
    file_keys_by_path: dict[str, str],
) -> str | None:
    import_text = _captured_import_text(captures)
    if import_text is None:
        return None
    resolved = resolve_import(import_text, str(source_path), str(scan_path))
    if resolved is None:
        return None
    return file_keys_by_path.get(
        _path_identity(_import_path(resolved, scan_path))
    )


def _add_host_imports(
    graph: dict[str, dict[str, Any]],
    filepath: str,
    source_path: Path,
    tree,
    query,
    resolve_import: Callable[[str, str, str], str | None],
    scan_path: Path,
    file_keys_by_path: dict[str, str],
) -> None:
    matches = _run_query(query, tree.root_node)
    for _pattern_idx, captures in matches:
        target = _resolve_import_target(
            captures, source_path, scan_path, resolve_import, file_keys_by_path
        )
        if target is None:
            continue
        graph[filepath]["imports"].add(target)
        if target in graph:
            graph[target]["importers"].add(filepath)


def _index_host_files(
    file_list: list[str],
    parser,
    spec: TreeSitterLangSpec,
    query,
    file_paths_by_key: dict[str, Path],
    graph: dict[str, dict[str, Any]],
    file_keys_by_path: dict[str, str],
    scan_path: Path,
    resolve_import: Callable[[str, str, str], str | None],
) -> dict[str, PhpClassSymbols]:
    php_symbols: dict[str, PhpClassSymbols] = {}
    for filepath in file_list:
        source_path = file_paths_by_key[filepath]
        cached = get_or_parse_tree(str(source_path), parser, spec.grammar)
        if cached is None:
            continue
        _source, tree = cached
        if spec.grammar == "php":
            php_symbols[filepath] = collect_php_class_symbols(tree.root_node)
            continue
        _add_host_imports(
            graph,
            filepath,
            source_path,
            tree,
            query,
            resolve_import,
            scan_path,
            file_keys_by_path,
        )
    return php_symbols


def finalize_graph_counts(graph: dict[str, dict[str, Any]]) -> None:
    """Populate dependency-graph node counts from their edge sets."""
    for data in graph.values():
        data["import_count"] = len(data["imports"])
        data["importer_count"] = len(data["importers"])


def ts_build_dep_graph(
    path: Path,
    spec: TreeSitterLangSpec,
    file_list: list[str],
    *,
    framework_extensions: tuple[str, ...] | None = None,
    framework_file_finder: Callable[[Path], list[str]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build a dependency graph from imports and native PHP class references.

    Returns the same shape as Python/TS dep graphs:
    {file: {"imports": set[str], "importers": set[str], "import_count": int, "importer_count": int}}

    When ``framework_extensions`` is a non-empty tuple (e.g. ``(".astro",
    ".svelte", ".vue")``), framework files are also read — with a regex over
    raw text, since they interleave JS/TS with syntax the host grammar cannot
    parse — and every import they resolve onto a ``file_list`` entry is
    recorded as an *importer* edge on that entry. Framework files are never
    added as graph nodes and never contribute ``imports``: they don't belong
    to the host language's extension set, so they must not surface in orphan
    or coupling reports. Their absolute path is the importer value, which is
    what ``detect_orphaned_files`` and the single-use detector expect of a
    non-node importer.

    ``framework_extensions=None`` or ``()`` disables all of this and returns
    exactly the graph the host-language pass produced.

    ``framework_file_finder`` decides *which* framework files are read; it is
    consulted only when ``framework_extensions`` is non-empty, so it can never
    widen the host-language result on its own. Callers should pass an
    exclude-aware finder built via ``make_file_finder``; when omitted, a plain
    ``find_source_files`` scan over ``path`` is used, which honours only the
    default exclusions.

    Imports that do not resolve to a scanned host file are skipped one by one:
    a framework file with one odd specifier still contributes its other edges.
    """
    if not spec.import_query:
        return {}
    resolve_import = spec.resolve_import
    if resolve_import is None:
        return {}

    parser, language = _get_parser(spec.grammar)
    if spec.grammar == "kotlin":
        from .kotlin import build_kotlin_graph

        return build_kotlin_graph(file_list, parser)

    query = _make_query(language, spec.import_query)

    scan_path = path.resolve()
    file_paths_by_key = {filepath: _source_path(filepath) for filepath in file_list}
    file_keys_by_path = _file_keys_by_path(file_paths_by_key)
    graph: dict[str, dict[str, Any]] = {}
    for f in file_list:
        graph[f] = {"imports": set(), "importers": set()}

    php_symbols = _index_host_files(
        file_list,
        parser,
        spec,
        query,
        file_paths_by_key,
        graph,
        file_keys_by_path,
        scan_path,
        resolve_import,
    )

    if php_symbols:
        add_php_class_reference_edges(graph, php_symbols)

    if framework_extensions:
        _add_framework_importers(
            graph=graph,
            file_keys_by_path=file_keys_by_path,
            framework_extensions=framework_extensions,
            framework_file_finder=framework_file_finder,
            spec=spec,
            scan_path=scan_path,
            path=path,
        )

    finalize_graph_counts(graph)
    return graph


def _framework_files(
    path: Path,
    framework_extensions: tuple[str, ...],
    framework_file_finder: Callable[[Path], list[str]] | None,
) -> list[str]:
    if framework_file_finder is not None:
        return framework_file_finder(path)
    return find_source_files(path, list(framework_extensions))


def _add_framework_import_match(
    match,
    importer_path: Path,
    importer: str,
    *,
    resolve_import,
    scan_path: Path,
    file_keys_by_path: dict[str, str],
    graph: dict[str, dict[str, Any]],
) -> None:
    try:
        resolved = resolve_import(match.group(1), str(importer_path), str(scan_path))
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        logger.debug(
            "tree-sitter framework import resolution failed for %s in %s: %s",
            match.group(1),
            importer_path,
            exc,
        )
        return
    if resolved is None:
        return
    host_key = file_keys_by_path.get(
        _path_identity(_import_path(resolved, scan_path))
    )
    if host_key is None:
        return
    graph[host_key]["importers"].add(importer)


def _add_framework_importers(
    *,
    graph: dict[str, dict[str, Any]],
    file_keys_by_path: dict[str, str],
    framework_extensions: tuple[str, ...],
    framework_file_finder: Callable[[Path], list[str]] | None,
    spec: TreeSitterLangSpec,
    scan_path: Path,
    path: Path,
) -> None:
    """Add framework files as importer edges on host-language graph nodes.

    Framework files (.astro/.svelte/.vue) carry imports in sections the host
    grammar cannot parse, so specifiers are read from raw text with
    ``_FRAMEWORK_IMPORT_RE`` and resolved through the spec's own
    ``resolve_import``, exactly like a host-language import. Resolution goes
    through the same ``_import_path`` + ``_path_identity`` mapping the host
    pass uses, so a framework import only lands on a file that is actually in
    ``file_list``.

    Only ``importers`` is touched: framework files are not graph nodes, so
    they never appear as keys and never gain ``imports``. The importer value is
    the framework file's absolute path, matching what the host pass stores for
    a path that is not a node.

    Every import is handled independently: an unreadable file or a specifier
    the resolver rejects is skipped without affecting the rest of the file or
    the scan.
    """
    resolve_import = spec.resolve_import
    if resolve_import is None:
        return

    framework_files = _framework_files(
        path, framework_extensions, framework_file_finder
    )

    for framework_file in sorted(set(framework_files)):
        importer_path = _source_path(framework_file)
        content = read_file_text(str(importer_path))
        if content is None:
            continue
        importer = file_keys_by_path.get(_path_identity(importer_path)) or str(
            importer_path
        )
        for match in _FRAMEWORK_IMPORT_RE.finditer(content):
            _add_framework_import_match(
                match,
                importer_path,
                importer,
                resolve_import=resolve_import,
                scan_path=scan_path,
                file_keys_by_path=file_keys_by_path,
                graph=graph,
            )

def make_ts_dep_builder(
    spec: TreeSitterLangSpec,
    file_finder: Callable[[Path], list[str]],
    *,
    framework_extensions: tuple[str, ...] | None = None,
    framework_file_finder: Callable[[Path], list[str]] | None = None,
) -> Callable[[Path], dict[str, dict[str, Any]]]:
    """Create a dep graph builder bound to a TreeSitterLangSpec + file finder.

    Returns a callable with signature (path: Path) -> dict,
    matching the contract expected by LangConfig.build_dep_graph.

    ``framework_extensions`` (e.g. ``(".astro", ".svelte", ".vue")``) turns on
    the framework importer pass described in ``ts_build_dep_graph``; when it is
    None or empty, framework files contribute nothing and the graph is exactly
    the host-language one. ``framework_file_finder`` chooses which framework
    files that pass reads — pass the exclude-aware finder built from the same
    user exclusions as the host finder so excluded framework files don't
    contribute edges. It is only consulted when ``framework_extensions`` is
    non-empty; when omitted, the pass scans ``path`` for those extensions
    itself, honouring only the default exclusions.
    """

    def build(path: Path) -> dict[str, dict[str, Any]]:
        file_list = file_finder(path)
        return ts_build_dep_graph(
            path,
            spec,
            file_list,
            framework_extensions=framework_extensions,
            framework_file_finder=framework_file_finder,
        )

    return build


__all__ = ["make_ts_dep_builder", "ts_build_dep_graph"]
