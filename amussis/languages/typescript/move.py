"""TypeScript move helpers for import replacement computation."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from amussis.base.discovery.paths import get_src_path
from amussis.languages._framework.base.move_sources import (
    compute_importer_changes,
    move_self_replacements,
)

VERIFY_HINT = "npx --no-install tsc --noEmit"
logger = logging.getLogger(__name__)


def _strip_ts_ext(path: str) -> str:
    """Strip .ts/.tsx/.js/.jsx extension from an import path."""
    for ext in (".tsx", ".ts", ".jsx", ".js"):
        if path.endswith(ext):
            return path[: -len(ext)]
    return path


def _compute_ts_specifiers(from_file: str, to_file: str) -> tuple[str | None, str]:
    """Compute both @/ alias and relative import specifiers for a TS file."""
    to_path = Path(to_file)
    src_path = get_src_path()

    alias = None
    if to_path == src_path or src_path in to_path.parents:
        to_rel_src = to_path.relative_to(src_path)
        alias = "@/" + _strip_ts_ext(str(to_rel_src).replace("\\", "/"))
        if alias.endswith("/index"):
            alias = alias[:-6]
    else:
        logger.debug(
            "Unable to compute TS alias for %s relative to src %s", to_file, src_path
        )

    from_dir = Path(from_file).parent
    relative = os.path.relpath(to_file, from_dir).replace("\\", "/")
    relative = _strip_ts_ext(relative)
    if not relative.startswith("."):
        relative = "./" + relative
    if relative.endswith("/index"):
        relative = relative[:-6]

    return alias, relative


def _quoted_specifier_replacements(
    content: str, old_spec: str | None, new_spec: str | None
) -> list[tuple[str, str]]:
    if old_spec is None or new_spec is None or old_spec == new_spec:
        return []
    replacements: list[tuple[str, str]] = []
    for quote in ("'", '"'):
        target = f"{quote}{old_spec}{quote}"
        if target in content:
            replacements.append((target, f"{quote}{new_spec}{quote}"))
    return replacements


def find_replacements(
    source_abs: str,
    dest_abs: str,
    graph: dict,
) -> dict[str, list[tuple[str, str]]]:
    """Compute all import string replacements needed for a TS file move."""
    entry = graph.get(source_abs)
    if not entry:
        return {}

    def _replacements_for(importer: str, content: str) -> list[tuple[str, str]]:
        old_alias, old_relative = _compute_ts_specifiers(importer, source_abs)
        new_alias, new_relative = _compute_ts_specifiers(importer, dest_abs)
        replacements = _quoted_specifier_replacements(
            content, old_alias, new_alias
        )
        return replacements + _quoted_specifier_replacements(
            content, old_relative, new_relative
        )

    return compute_importer_changes(
        entry,
        source_abs,
        language="TypeScript",
        logger=logger,
        replacements_for=_replacements_for,
    )


def _self_import_replacements(
    content: str,
    entry: dict,
    source_abs: str,
    dest_abs: str,
) -> list[tuple[str, str]]:
    replacements: list[tuple[str, str]] = []
    for imported_file in entry.get("imports", set()):
        _, old_relative = _compute_ts_specifiers(source_abs, imported_file)
        _, new_relative = _compute_ts_specifiers(dest_abs, imported_file)
        if old_relative == new_relative:
            continue
        for quote in ("'", '"'):
            target = f"{quote}{old_relative}{quote}"
            if target in content:
                replacements.append(
                    (target, f"{quote}{new_relative}{quote}")
                )
    return replacements


def find_self_replacements(
    source_abs: str,
    dest_abs: str,
    graph: dict,
) -> list[tuple[str, str]]:
    """Compute replacements for the moved file's own relative imports."""
    return move_self_replacements(
        source_abs,
        graph,
        language="TypeScript",
        logger=logger,
        build=lambda content, entry: _self_import_replacements(
            content, entry, source_abs, dest_abs
        ),
    )


def filter_intra_package_importer_changes(
    source_file: str,
    replacements: list[tuple[str, str]],
    moving_files: set[str],
) -> list[tuple[str, str]]:
    """TypeScript intra-package importer changes are valid as-is."""
    del source_file, moving_files
    return replacements


def filter_directory_self_changes(
    source_file: str,
    self_changes: list[tuple[str, str]],
    moving_files: set[str],
) -> list[tuple[str, str]]:
    """TypeScript self-import changes remain valid when moving directories."""
    del source_file, moving_files
    return self_changes
