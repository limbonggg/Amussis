"""Scan-scoped Python source text sharing.

Every Python detector sweeps the same corpus, and each historically read the
files itself. ``amussis.base.discovery.source.read_file_text`` already offers a
scan-scoped, byte-budgeted cache, so single-reader phases resolve through it
and repeated reads inside one scan hit memory.

A budgeted LRU cannot cover a corpus larger than its budget. Detectors sweep
files in the same order, so when the next detector restarts at the first file
the entry has already been evicted. Phases that call more than one
file-reading detector therefore open a phase-scoped content map: every file is
read once, detectors resolve through the map, and the map is dropped when the
phase ends. Both paths return the same decoded text for the same file, and an
unreadable file is reported as ``None`` exactly as a failed read was before.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_py_files, read_file_text

_SOURCE_MAP: ContextVar[dict[str, str] | None] = ContextVar(
    "python_source_map", default=None
)


def _resolve_source_key(filepath: str) -> str:
    """Canonicalise a detector's path spelling.

    Detectors do not spell the same file alike: the dependency graph resolves
    keys to real paths while other detectors join relative discovery keys onto
    the project root. ``resolve()`` collapses both spellings (and symlinks)
    into one key, so the phase map and the shared scan cache each store a
    single entry per file.
    """
    path = Path(filepath)
    if path.is_absolute():
        return str(path.resolve())
    return str((get_project_root() / path).resolve())


def read_python_source(filepath: str) -> str | None:
    """Read Python source, preferring the active phase's content map."""
    mapping = _SOURCE_MAP.get()
    if mapping is not None:
        content = mapping.get(_resolve_source_key(filepath))
        if content is not None:
            return content
    return read_file_text(_resolve_source_key(filepath))


@contextmanager
def source_cache_scope(path: str | Path) -> Iterator[None]:
    """Hold every Python file under ``path`` in memory for one phase.

    The map is built through ``read_file_text`` so a cache pass that already
    holds a file shares the same string object. Nested scopes keep the outer
    map: a phase that calls another scoped phase must not drop the map the
    outer phase is still using.
    """
    if _SOURCE_MAP.get() is not None:
        yield
        return

    mapping: dict[str, str] = {}
    for filepath in find_py_files(path):
        key = _resolve_source_key(filepath)
        if key in mapping:
            continue
        content = read_file_text(key)
        if content is not None:
            mapping[key] = content

    token = _SOURCE_MAP.set(mapping)
    try:
        yield
    finally:
        _SOURCE_MAP.reset(token)


__all__ = ["read_python_source", "source_cache_scope"]
