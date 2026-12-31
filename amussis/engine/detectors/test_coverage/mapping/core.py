"""Test coverage mapping — import resolution, naming conventions, quality analysis."""

from __future__ import annotations

import logging
import os

from amussis.base.discovery.paths import get_project_root
from .analysis import (
    _build_prod_by_module,
    transitive_coverage,
)
from .analysis import (
    analyze_test_quality as _analyze_test_quality,
)
from .analysis import (
    build_production_test_index as _build_production_test_index,
)
from .analysis import (
    build_test_import_index as _build_test_import_index,
)
from .analysis import (
    get_test_files_for_prod as _get_test_files_for_prod,
)
from .imports import (
    _ImportResolutionContext,
    _infer_lang_name,
    _load_lang_test_coverage_module,
    _parse_test_imports,
    _resolution_context,
    _resolve_barrel_reexports,
)
from ..io import (
    accepts_read_text_fn,
    pass_reader,
    read_coverage_file,
)

logger = logging.getLogger(__name__)


def _build_prod_module_index(production_files: set[str]) -> dict[str, str]:
    """Build a mapping from module basename/dotted-path to full file path."""
    return _build_prod_by_module(
        production_files,
        project_root=str(get_project_root()),
    )


def _graph_tested_file_imports(
    graph: dict, test_file: str, production_files: set[str]
) -> set[str]:
    entry = graph.get(test_file)
    if entry is None:
        return set()
    return {
        imported
        for imported in entry.get("imports", set())
        if imported in production_files
    }


def _graph_tested_imports(
    graph: dict,
    test_files: set[str],
    production_files: set[str],
    prod_by_module: dict[str, str],
    lang_name: str | None,
    *,
    resolution_context: _ImportResolutionContext | None = None,
) -> set[str]:
    """Follow import graph edges from test files to find directly-tested production files."""
    tested: set[str] = set()
    for tf in test_files:
        tested |= _graph_tested_file_imports(graph, tf, production_files)
        tested |= _parse_test_imports(
            tf,
            production_files,
            prod_by_module,
            lang_name,
            resolution_context=resolution_context,
        )
    return tested


def _expand_barrel_targets(
    *,
    tested: set[str],
    barrel_basenames: set[str],
    production_files: set[str],
    lang_name: str | None,
    resolution_context: _ImportResolutionContext | None = None,
) -> set[str]:
    """Expand barrel/index file imports to the actual modules they re-export."""
    extra: set[str] = set()
    barrel_files = [f for f in tested if os.path.basename(f) in barrel_basenames]
    reader = pass_reader("barrel_reexports")
    for bf in barrel_files:
        extra |= _resolve_barrel_reexports(
            bf,
            production_files,
            lang_name,
            read_text_fn=reader,
            resolution_context=resolution_context,
        )
    return extra


def _facade_import_targets(
    filepath: str,
    entry: dict,
    production_files: set[str],
    has_logic,
) -> set[str]:
    read_result = read_coverage_file(
        filepath, context="coverage_import_mapping_facade_logic"
    )
    if not read_result.ok:
        return set()
    if has_logic(filepath, read_result.content):
        return set()
    return {
        imported
        for imported in entry.get("imports", set())
        if imported in production_files
    }


def _expand_facade_targets(
    *,
    tested: set[str],
    graph: dict,
    production_files: set[str],
    has_logic,
) -> set[str]:
    """Expand facade imports to their underlying implementation files.

    If a directly-tested file has no testable logic (pure re-export facade),
    promote its imports to directly tested.  This prevents false
    "transitive_only" issues for internal modules behind facades like
    work_queue.py -> _work_queue/core.py.
    """
    facade_targets: set[str] = set()
    for f in list(tested):
        entry = graph.get(f)
        if entry is None:
            continue
        facade_targets |= _facade_import_targets(
            f, entry, production_files, has_logic
        )
    return facade_targets


def import_based_mapping(
    graph: dict,
    test_files: set[str],
    production_files: set[str],
    lang_name: str | None = None,
) -> set[str]:
    """Map test files to production files via import edges."""
    lang_name = lang_name or _infer_lang_name(test_files, production_files)
    mod = _load_lang_test_coverage_module(lang_name)

    prod_by_module = _build_prod_module_index(production_files)
    resolution_context = _resolution_context(
        mod,
        production_files,
        pass_reader("coverage_import_mapping_resolve"),
    )
    tested = _graph_tested_imports(
        graph,
        test_files,
        production_files,
        prod_by_module,
        lang_name,
        resolution_context=resolution_context,
    )

    barrel_basenames: set[str] = getattr(mod, "BARREL_BASENAMES", set())
    if barrel_basenames:
        tested |= _expand_barrel_targets(
            tested=tested,
            barrel_basenames=barrel_basenames,
            production_files=production_files,
            lang_name=lang_name,
            resolution_context=resolution_context,
        )

    has_logic = getattr(mod, "has_testable_logic", None)
    if callable(has_logic):
        tested |= _expand_facade_targets(
            tested=tested,
            graph=graph,
            production_files=production_files,
            has_logic=has_logic,
        )

    return tested


def _map_test_to_source(
    test_path: str,
    production_set: set[str],
    lang_name: str,
) -> str | None:
    """Match a test file to a production file using language conventions."""
    mod = _load_lang_test_coverage_module(lang_name)
    mapper = getattr(mod, "map_test_to_source", None)
    if callable(mapper):
        return mapper(test_path, production_set)
    return None


def _map_test_to_sources(
    test_path: str,
    production_set: set[str],
    lang_name: str,
) -> set[str]:
    """Match a test file to every production file it covers by language scope.

    Optional plural hook for languages whose test scope is wider than one
    name-paired file (Go tests cover their whole package). Returns an empty
    set when the language module does not define it.
    """
    mod = _load_lang_test_coverage_module(lang_name)
    mapper = getattr(mod, "map_test_to_sources", None)
    if callable(mapper):
        return mapper(test_path, production_set)
    return set()


def naming_based_mapping(
    test_files: set[str],
    production_files: set[str],
    lang_name: str,
) -> set[str]:
    """Map test files to production files by naming conventions.

    Languages that ship a ``test_coverage`` hook use its mapper; every other
    adapter falls back to generic marker stripping (``test_``/``spec_``
    prefixes, ``_test``/``_spec`` suffixes) so a conventionally named test
    file still credits its production file.
    """
    tested = set()

    prod_by_basename: dict[str, list[str]] = {}
    for p in production_files:
        bn = os.path.basename(p)
        prod_by_basename.setdefault(bn, []).append(p)

    for tf in test_files:
        tested |= _map_test_to_sources(tf, production_files, lang_name)

        matched = _map_test_to_source(tf, production_files, lang_name)
        if matched:
            tested.add(matched)
            continue

        basename = os.path.basename(tf)
        src_name = _strip_test_markers(basename, lang_name)
        owners = prod_by_basename.get(src_name, []) if src_name else []
        if len(owners) == 1:
            tested.add(owners[0])

    return tested


def promote_owner_coverage(
    directly_tested: set[str],
    transitively_tested: set[str],
    production_files: set[str],
    lang_name: str,
) -> set[str]:
    """Promote language-specific child modules covered through an owner boundary."""
    mod = _load_lang_test_coverage_module(lang_name)
    promoter = getattr(mod, "promote_owner_covered_files", None)
    if not callable(promoter):
        return set()
    if accepts_read_text_fn(promoter):
        return set(
            promoter(
                directly_tested,
                transitively_tested,
                production_files,
                read_text_fn=pass_reader("promote_owner_covered_files"),
            )
        )
    return set(promoter(directly_tested, transitively_tested, production_files))


_GENERIC_TEST_PREFIXES = ("test_", "spec_")
_GENERIC_TEST_SUFFIXES = ("_test", "_spec")


def _generic_strip_test_markers(basename: str) -> str | None:
    """Strip common test markers for languages without a coverage hook.

    The four markers are the cross-language lowest common denominator; a
    language whose conventions differ ships its own ``strip_test_markers``
    hook, which takes precedence.
    """
    stem, ext = os.path.splitext(basename)
    if not stem or not ext:
        return None
    for prefix in _GENERIC_TEST_PREFIXES:
        if stem.startswith(prefix) and len(stem) > len(prefix):
            return f"{stem[len(prefix):]}{ext}"
    for suffix in _GENERIC_TEST_SUFFIXES:
        if stem.endswith(suffix) and len(stem) > len(suffix):
            return f"{stem[: -len(suffix)]}{ext}"
    return None


def _strip_test_markers(basename: str, lang_name: str) -> str | None:
    """Strip test naming markers from a basename to derive source basename.

    A language hook wins; hook-less adapters get the generic fallback.
    """
    mod = _load_lang_test_coverage_module(lang_name)
    strip_markers = getattr(mod, "strip_test_markers", None)
    if callable(strip_markers):
        return strip_markers(basename)
    return _generic_strip_test_markers(basename)


def analyze_test_quality(
    test_files: set[str],
    lang_name: str,
) -> dict[str, dict]:
    """Analyze test quality per file."""
    return _analyze_test_quality(
        test_files,
        lang_name,
        load_lang_module=_load_lang_test_coverage_module,
        read_coverage_file_fn=read_coverage_file,
        logger=logger,
    )


def get_test_files_for_prod(
    prod_file: str,
    test_files: set[str],
    graph: dict,
    lang_name: str,
    parsed_imports_by_test: dict[str, set[str]] | None = None,
) -> list[str]:
    """Find which test files exercise a given production file."""
    return _get_test_files_for_prod(
        prod_file,
        test_files,
        graph,
        lang_name,
        parsed_imports_by_test,
        parse_test_imports_fn=_parse_test_imports,
        map_test_to_source_fn=_map_test_to_source,
        map_test_to_sources_fn=_map_test_to_sources,
        project_root=str(get_project_root()),
    )


def build_test_import_index(
    test_files: set[str],
    production_files: set[str],
    lang_name: str,
) -> dict[str, set[str]]:
    """Parse test import sources once, producing a test->production import index."""
    return _build_test_import_index(
        test_files,
        production_files,
        lang_name,
        parse_test_imports_fn=_parse_test_imports,
        project_root=str(get_project_root()),
    )


def build_production_test_index(
    test_files: set[str],
    production_files: set[str],
    graph: dict,
    lang_name: str,
    parsed_imports_by_test: dict[str, set[str]],
) -> dict[str, list[str]]:
    """Index direct tests by production file without quadratic resolution."""
    return _build_production_test_index(
        test_files,
        production_files,
        graph,
        lang_name,
        parsed_imports_by_test,
        map_test_to_source_fn=_map_test_to_source,
    )


__all__ = [
    "analyze_test_quality",
    "build_production_test_index",
    "build_test_import_index",
    "get_test_files_for_prod",
    "import_based_mapping",
    "naming_based_mapping",
    "promote_owner_coverage",
    "transitive_coverage",
    "_build_prod_module_index",
    "_map_test_to_source",
    "_strip_test_markers",
]
