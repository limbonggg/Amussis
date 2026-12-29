"""Import-resolution helpers shared by coverage mapping."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure

from .._lang_loader import (
    _load_lang_test_coverage_module,
)
from ..io import (
    accepts_read_text_fn,
    pass_reader,
    read_coverage_file,
)

logger = logging.getLogger(__name__)


def _infer_lang_name(test_files: set[str], production_files: set[str]) -> str | None:
    """Infer language from known file extensions when explicit lang is unavailable."""
    paths = list(test_files) + list(production_files)
    ext_to_lang = {
        ".py": "python",
        ".pyi": "python",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".js": "javascript",
        ".jsx": "javascript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".cs": "csharp",
        ".php": "php",
        ".go": "go",
        ".rs": "rust",
    }
    counts: dict[str, int] = {}
    for file_path in paths:
        suffix = Path(file_path).suffix.lower()
        lang_name = ext_to_lang.get(suffix)
        if not lang_name:
            continue
        counts[lang_name] = counts.get(lang_name, 0) + 1
    if counts:
        return max(counts.items(), key=lambda item: item[1])[0]
    return None


def _discover_additional_test_mapping_files(
    test_files: set[str],
    production_files: set[str],
    lang_name: str | None = None,
) -> set[str]:
    """Allow language hooks to contribute mapping-only files for coverage discovery."""
    if lang_name is None:
        lang_name = _infer_lang_name(test_files, production_files)
    mod = _load_lang_test_coverage_module(lang_name)
    discover = getattr(mod, "discover_test_mapping_files", None)
    if not callable(discover):
        return set()

    discovered = discover(test_files, production_files)
    if not discovered:
        return set()

    result: set[str] = set()
    for path in discovered:
        if not path:
            continue
        result.add(str(Path(path).resolve()))
    return result


_CONTEXT_ATTR = "_amussis_import_resolution_context"


class _ImportResolutionContext:
    """Resolution state shared by every hook call of one detector pass.

    ``pass_reader`` hands out one stable reader per context for a whole pass,
    and its identity is the documented cache key language hooks use. Hanging
    the index and memos off that reader keeps them scoped to the pass without
    a module-global cache that would leak entries across scans.
    """

    __slots__ = ("memo", "mod", "path_index", "production_files")

    def __init__(
        self,
        mod: object,
        production_files: set[str],
        path_index: object | None,
    ) -> None:
        self.mod = mod
        self.production_files = production_files
        self.path_index = path_index
        self.memo: dict[object, object] = {}


@lru_cache(maxsize=None)
def _accepts_keyword(hook: object, keyword: str) -> bool:
    """Whether a language hook takes an optional keyword; memoized per hook."""
    if not callable(hook):
        return False
    try:
        return keyword in inspect.signature(hook).parameters
    except (TypeError, ValueError):
        return False


def _is_usable_context(
    context: object,
    mod: object,
    production_files: set[str],
) -> bool:
    return (
        isinstance(context, _ImportResolutionContext)
        and context.production_files is production_files
        and context.mod is mod
    )


def _find_existing_context(
    existing_entries: object,
    mod: object,
    production_files: set[str],
) -> _ImportResolutionContext | None:
    if not isinstance(existing_entries, list):
        return None
    for entry_mod, entry_context in existing_entries:
        if entry_mod is mod and entry_context.production_files is production_files:
            if _is_usable_context(entry_context, mod, production_files):
                return entry_context
            return None
    return None


def _build_path_index(mod: object, production_files: set[str]) -> object | None:
    builder = getattr(mod, "build_resolution_index", None)
    return builder(production_files) if callable(builder) else None


def _store_context(
    read_text_fn: Callable[[str], str | None],
    existing_entries: object,
    mod: object,
    context: _ImportResolutionContext,
) -> None:
    if isinstance(existing_entries, list):
        existing_entries.append((mod, context))
        return
    try:
        setattr(read_text_fn, _CONTEXT_ATTR, [(mod, context)])
    except (AttributeError, TypeError) as exc:
        log_best_effort_failure(
            logger, "store import-resolution context on the pass reader", exc
        )


def _resolution_context(
    mod: object,
    production_files: set[str],
    read_text_fn: Callable[[str], str | None] | None,
) -> _ImportResolutionContext | None:
    """Per-pass context for one production set, or None when nothing is shared.

    The context lives on the stable pass reader, so every test file of a scan
    reuses one production index and one barrel-expansion memo. It is never
    stored in a module global: when the pass ends the reader dies and the
    context with it.
    """
    if read_text_fn is None:
        return None
    existing_entries = getattr(read_text_fn, _CONTEXT_ATTR, None)
    existing = _find_existing_context(existing_entries, mod, production_files)
    if existing is not None:
        return existing
    path_index = _build_path_index(mod, production_files)
    barrel_resolver = getattr(mod, "resolve_barrel_reexports", None)
    if path_index is None and not _accepts_keyword(barrel_resolver, "memo"):
        return None
    context = _ImportResolutionContext(mod, production_files, path_index)
    _store_context(read_text_fn, existing_entries, mod, context)
    return context


def _resolve_import(
    spec: str,
    test_path: str,
    production_files: set[str],
    lang_name: str | None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
    resolution_context: _ImportResolutionContext | None = None,
) -> str | None:
    mod = _load_lang_test_coverage_module(lang_name)
    resolver = getattr(mod, "resolve_import_spec", None)
    if not callable(resolver):
        return None
    kwargs: dict[str, object] = {}
    if read_text_fn is not None and accepts_read_text_fn(resolver):
        kwargs["read_text_fn"] = read_text_fn
    if resolution_context is not None and _accepts_keyword(resolver, "path_index"):
        kwargs["path_index"] = resolution_context.path_index
    return resolver(spec, test_path, production_files, **kwargs)


def _resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    lang_name: str | None = None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
    resolution_context: _ImportResolutionContext | None = None,
) -> set[str]:
    """Resolve one-hop re-exports using language-specific helpers."""
    if lang_name is None:
        lang_name = _infer_lang_name({filepath}, production_files)
    mod = _load_lang_test_coverage_module(lang_name)
    resolver = getattr(mod, "resolve_barrel_reexports", None)
    if not callable(resolver):
        return set()
    if resolution_context is None:
        resolution_context = _resolution_context(mod, production_files, read_text_fn)
    kwargs: dict[str, object] = {}
    if read_text_fn is not None and accepts_read_text_fn(resolver):
        kwargs["read_text_fn"] = read_text_fn
    if resolution_context is not None:
        if _accepts_keyword(resolver, "path_index"):
            kwargs["path_index"] = resolution_context.path_index
        if _accepts_keyword(resolver, "memo"):
            kwargs["memo"] = resolution_context.memo
    return resolver(filepath, production_files, **kwargs)


def _fallback_module_lookup(
    spec: str, prod_by_module: dict[str, str]
) -> str | None:
    cleaned = spec.lstrip("./").replace("/", ".")
    parts = cleaned.split(".")
    for i in range(len(parts), 0, -1):
        candidate = ".".join(parts[:i])
        if candidate in prod_by_module:
            return prod_by_module[candidate]
    return None


def _barrel_expansion(
    resolved: str,
    production_files: set[str],
    lang_name: str | None,
    reader: Callable[[str], str | None],
    resolution_context: _ImportResolutionContext | None,
) -> set[str]:
    return _resolve_barrel_reexports(
        resolved,
        production_files,
        lang_name,
        read_text_fn=reader,
        resolution_context=resolution_context,
    )


def _resolved_spec_files(
    spec: str,
    *,
    test_path: str,
    production_files: set[str],
    prod_by_module: dict[str, str],
    lang_name: str | None,
    mod: object,
    reader: Callable[[str], str | None],
    resolution_context: _ImportResolutionContext | None,
) -> set[str]:
    resolved = _resolve_import(
        spec,
        test_path,
        production_files,
        lang_name,
        read_text_fn=reader,
        resolution_context=resolution_context,
    )
    if resolved:
        return {resolved} | _barrel_expansion(
            resolved, production_files, lang_name, reader, resolution_context
        )
    if not getattr(mod, "ALLOW_MODULE_NAME_FALLBACK", True):
        return set()
    fallback = _fallback_module_lookup(spec, prod_by_module)
    if not fallback:
        return set()
    return {fallback} | _barrel_expansion(
        fallback, production_files, lang_name, reader, resolution_context
    )


def _parse_test_imports(
    test_path: str,
    production_files: set[str],
    prod_by_module: dict[str, str],
    lang_name: str | None = None,
    resolution_context: _ImportResolutionContext | None = None,
) -> set[str]:
    """Parse import statements from a test file and resolve production files."""
    tested: set[str] = set()
    read_result = read_coverage_file(test_path, context="coverage_import_mapping_parse")
    if not read_result.ok:
        return tested
    content = read_result.content

    if lang_name is None:
        lang_name = _infer_lang_name({test_path}, production_files)

    mod = _load_lang_test_coverage_module(lang_name)
    parse_specs = getattr(mod, "parse_test_import_specs", None)
    if not callable(parse_specs):
        return tested

    specs = parse_specs(content, test_path)
    extract_dynamic = getattr(mod, "extract_dynamic_import_specs", None)
    if callable(extract_dynamic):
        specs.extend(extract_dynamic(content))
    reader = pass_reader("coverage_import_mapping_resolve")
    if resolution_context is None:
        resolution_context = _resolution_context(mod, production_files, reader)
    seen: set[str] = set()
    for spec in specs:
        if not spec or spec in seen:
            continue
        seen.add(spec)
        tested |= _resolved_spec_files(
            spec,
            test_path=test_path,
            production_files=production_files,
            prod_by_module=prod_by_module,
            lang_name=lang_name,
            mod=mod,
            reader=reader,
            resolution_context=resolution_context,
        )
    return tested


__all__ = [
    "_discover_additional_test_mapping_files",
    "_infer_lang_name",
    "_load_lang_test_coverage_module",
    "_parse_test_imports",
    "_resolve_barrel_reexports",
]
