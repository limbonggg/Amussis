"""Import-resolution helpers shared by coverage mapping."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.engine.detectors.test_coverage._lang_loader import (
    _load_lang_test_coverage_module,
)
from amussis.engine.detectors.test_coverage.io import (
    accepts_read_text_fn,
    pass_reader,
    read_coverage_file,
)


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


def _resolve_import(
    spec: str,
    test_path: str,
    production_files: set[str],
    lang_name: str | None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> str | None:
    mod = _load_lang_test_coverage_module(lang_name)
    resolver = getattr(mod, "resolve_import_spec", None)
    if callable(resolver):
        if read_text_fn is not None and accepts_read_text_fn(resolver):
            return resolver(
                spec, test_path, production_files, read_text_fn=read_text_fn
            )
        return resolver(spec, test_path, production_files)
    return None


def _resolve_barrel_reexports(
    filepath: str,
    production_files: set[str],
    lang_name: str | None = None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Resolve one-hop re-exports using language-specific helpers."""
    if lang_name is None:
        lang_name = _infer_lang_name({filepath}, production_files)
    mod = _load_lang_test_coverage_module(lang_name)
    resolver = getattr(mod, "resolve_barrel_reexports", None)
    if callable(resolver):
        if read_text_fn is not None and accepts_read_text_fn(resolver):
            return resolver(
                filepath, production_files, read_text_fn=read_text_fn
            )
        return resolver(filepath, production_files)
    return set()


def _parse_test_imports(
    test_path: str,
    production_files: set[str],
    prod_by_module: dict[str, str],
    lang_name: str | None = None,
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
    seen: set[str] = set()
    for spec in specs:
        if not spec or spec in seen:
            continue
        seen.add(spec)

        resolved = _resolve_import(
            spec, test_path, production_files, lang_name, read_text_fn=reader
        )
        if resolved:
            tested.add(resolved)
            tested |= _resolve_barrel_reexports(
                resolved, production_files, lang_name, read_text_fn=reader
            )
            continue

        if not getattr(mod, "ALLOW_MODULE_NAME_FALLBACK", True):
            continue

        cleaned = spec.lstrip("./").replace("/", ".")
        parts = cleaned.split(".")
        for i in range(len(parts), 0, -1):
            candidate = ".".join(parts[:i])
            if candidate in prod_by_module:
                resolved = prod_by_module[candidate]
                tested.add(resolved)
                tested |= _resolve_barrel_reexports(
                    resolved,
                    production_files,
                    lang_name,
                    read_text_fn=reader,
                )
                break

    return tested


__all__ = [
    "_discover_additional_test_mapping_files",
    "_infer_lang_name",
    "_load_lang_test_coverage_module",
    "_parse_test_imports",
    "_resolve_barrel_reexports",
]
