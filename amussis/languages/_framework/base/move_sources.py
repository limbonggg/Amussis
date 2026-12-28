"""Shared file-reading and importer-scan helpers for language move passes."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.languages._framework.base.move_helpers import dedup_replacements


def read_move_file(path: str, logger: logging.Logger, action: str) -> str | None:
    """Read a move participant, logging a best-effort failure and returning None."""
    try:
        return Path(path).read_text()
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(logger, action, exc)
        return None


def read_importer_text(
    importer: str, logger: logging.Logger, language: str
) -> str | None:
    """Read one importing file for *language*'s move replacement pass."""
    return read_move_file(importer, logger, f"read importer for {language} move {importer}")


def read_moved_source(
    source_abs: str, logger: logging.Logger, language: str
) -> str | None:
    """Read the moved file's own source for *language*'s self-replacement pass."""
    return read_move_file(
        source_abs, logger, f"read moved {language} source {source_abs}"
    )


def compute_importer_changes(
    entry: dict,
    source_abs: str,
    *,
    language: str,
    logger: logging.Logger,
    replacements_for: Callable[[str, str], list[tuple[str, str]]],
) -> dict[str, list[tuple[str, str]]]:
    """Build per-importer replacements from one graph entry's importers."""
    changes: dict[str, list[tuple[str, str]]] = {}
    for importer in entry.get("importers", set()):
        if importer == source_abs:
            continue
        content = read_importer_text(importer, logger, language)
        if content is None:
            continue
        replacements = replacements_for(importer, content)
        if replacements:
            changes[importer] = dedup_replacements(replacements)
    return changes


def move_self_replacements(
    source_abs: str,
    graph: dict,
    *,
    language: str,
    logger: logging.Logger,
    build: Callable[[str, dict], list[tuple[str, str]]],
) -> list[tuple[str, str]]:
    """Read the moved file once and deduplicate the callback's replacements."""
    entry = graph.get(source_abs)
    if not entry:
        return []
    content = read_moved_source(source_abs, logger, language)
    if content is None:
        return []
    return dedup_replacements(build(content, entry))


__all__ = [
    "compute_importer_changes",
    "move_self_replacements",
    "read_importer_text",
    "read_move_file",
    "read_moved_source",
]
