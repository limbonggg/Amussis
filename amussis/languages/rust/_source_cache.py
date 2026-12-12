"""Scan-scoped Rust source sharing: raw reads plus stripped companions.

Every Rust detector historically re-read the corpus through
``read_text_or_none`` and re-ran its own ``strip_rust_comments`` char scan
(PERF-P0-2: ~4-5 s of redundant read+strip at 68k LOC). This module routes
policy/smell/deps/extractor reads through the scan-scoped
``read_file_text`` cache and memoizes the derived views detectors actually
need — comment-stripped (preserve_lines), stripped (compact), and
string-masked.

Invalidation is by stat fingerprint, not by pass bookkeeping: every path
entry stores ``(st_ino, st_mtime_ns, st_size)`` and is revalidated on hit;
a changed file re-reads. ``clear_rust_text_cache`` exists for tests/direct
API hygiene but correctness never depends on callers remembering it. The
content memo retains the exact string object it keyed on, so a hit is
verified by identity (`is`), never trusted from address+length alone.
Outside an open pass the helper reads through ``read_file_text`` uncached,
exactly like the previous direct reads.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import os

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import is_file_cache_enabled, read_file_text
from amussis.languages.rust.support_manifest import read_text_or_none as _direct_read
from amussis.languages.rust.support_strip import (
    mask_rust_string_literals_preserve_lines,
    strip_rust_comments,
)


def _direct_read_text(path: Path | str) -> str | None:
    return _direct_read(path)

_MAX_BYTES = 64 * 1024 * 1024


class _RustTextEntry:
    __slots__ = ("raw", "stripped_lines", "stripped", "masked", "cost", "fingerprint")

    def __init__(self, raw: str, fingerprint: tuple[int, int, int] | None) -> None:
        self.raw = raw
        self.stripped_lines: str | None = None
        self.stripped: str | None = None
        self.masked: str | None = None
        self.cost = len(raw.encode("utf-8", "replace")) + 96
        self.fingerprint = fingerprint


def _fingerprint(key: str) -> tuple[int, int, int] | None:
    try:
        st = os.stat(key)
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


_cache: OrderedDict[str, _RustTextEntry] = OrderedDict()
_cache_bytes = 0


def _cache_key(filepath: str | Path) -> str:
    path = Path(str(filepath))
    if path.is_absolute():
        return str(path.resolve())
    return str((get_project_root() / path).resolve())


def clear_rust_text_cache() -> None:
    """Drop the Rust text memo. Called at scan boundaries by tests/direct API."""
    global _cache_bytes, _content_views_bytes
    _cache.clear()
    _cache_bytes = 0
    _content_views.clear()
    _content_views_bytes = 0


def _entry_for(filepath: str | Path) -> _RustTextEntry | None:
    global _cache_bytes
    key = _cache_key(filepath)
    if is_file_cache_enabled():
        hit = _cache.get(key)
        if hit is not None and hit.fingerprint == _fingerprint(key):
            _cache.move_to_end(key)
            return hit
        if hit is not None:
            del _cache[key]
            _cache_bytes -= hit.cost
            # Fingerprint changed: the scan pass cache may hold the old
            # text too, so read directly rather than through it.
            raw = _direct_read_text(key)
            if raw is not None:
                entry = _RustTextEntry(raw, _fingerprint(key))
                if entry.cost <= _MAX_BYTES:
                    _cache[key] = entry
                    _cache_bytes += entry.cost
                    while _cache_bytes > _MAX_BYTES and _cache:
                        _, evicted = _cache.popitem(last=False)
                        _cache_bytes -= evicted.cost
                return entry
        raw = read_file_text(key)
        if raw is None:
            # Fall back to the direct reader for paths the scan cache
            # resolved differently (e.g. project-external fixtures); the
            # returned text is identical either way.
            raw = _direct_read_text(key)
        if raw is None:
            return None
        entry = _RustTextEntry(raw, _fingerprint(key))
        if entry.cost <= _MAX_BYTES:
            _cache[key] = entry
            _cache_bytes += entry.cost
            while _cache_bytes > _MAX_BYTES and _cache:
                _, evicted = _cache.popitem(last=False)
                _cache_bytes -= evicted.cost
        return entry
    raw = read_file_text(key)
    if raw is None:
        raw = _direct_read_text(key)
    if raw is None:
        return None
    return _RustTextEntry(raw, None)


def read_rust_text(filepath: str | Path) -> str | None:
    """Read Rust source, sharing the scan-scoped text cache when a pass is open."""
    entry = _entry_for(filepath)
    return entry.raw if entry is not None else None


def read_rust_stripped_lines(filepath: str | Path) -> str | None:
    """Comment-stripped (preserve_lines=True) view, memoized per scan pass."""
    entry = _entry_for(filepath)
    if entry is None:
        return None
    if entry.stripped_lines is None:
        entry.stripped_lines = strip_rust_comments(entry.raw, preserve_lines=True)
    return entry.stripped_lines


def read_rust_stripped(filepath: str | Path) -> str | None:
    """Comment-stripped (compact) view, memoized per scan pass."""
    entry = _entry_for(filepath)
    if entry is None:
        return None
    if entry.stripped is None:
        entry.stripped = strip_rust_comments(entry.raw)
    return entry.stripped


def read_rust_masked(filepath: str | Path) -> str | None:
    """String-masked stripped view (import-hygiene masking), memoized per pass."""
    entry = _entry_for(filepath)
    if entry is None:
        return None
    if entry.masked is None:
        if entry.stripped_lines is None:
            entry.stripped_lines = strip_rust_comments(entry.raw, preserve_lines=True)
        entry.masked = mask_rust_string_literals_preserve_lines(entry.stripped_lines)
    return entry.masked


def rust_text_views(
    filepath: str | Path,
) -> tuple[str | None, str | None, str | None]:
    """Return (raw, stripped_preserve_lines, masked) sharing one entry."""
    entry = _entry_for(filepath)
    if entry is None:
        return None, None, None
    if entry.stripped_lines is None:
        entry.stripped_lines = strip_rust_comments(entry.raw, preserve_lines=True)
    if entry.masked is None:
        entry.masked = mask_rust_string_literals_preserve_lines(entry.stripped_lines)
    return entry.raw, entry.stripped_lines, entry.masked


# Content-identity memo for whole-file derived views. Block readers receive
# raw `content` strings (not paths), so the path-keyed cache cannot serve
# them. The memo RETAINS the exact content object in its value and verifies
# hits with `is`, so a recycled id() can never produce a wrong hit: a new
# string reusing a dead address fails the identity check and recomputes.
# Bounded; cleared with the path cache.
class _ContentView:
    __slots__ = ("content", "stripped", "masked", "cost")

    def __init__(self, content: str, stripped: str, masked: str) -> None:
        self.content = content
        self.stripped = stripped
        self.masked = masked
        self.cost = (
            len(content.encode("utf-8", "replace"))
            + len(stripped.encode("utf-8", "replace"))
            + len(masked.encode("utf-8", "replace"))
            + 96
        )


_content_views: OrderedDict[int, _ContentView] = OrderedDict()
_content_views_bytes = 0


def masked_views_of(content: str) -> tuple[str, str]:
    """Return (stripped_preserve_lines, masked) for ``content``, memoized.

    A hit requires the retained object to BE ``content`` (`is`); address
    reuse after a temporary is freed therefore misses and recomputes.
    """
    global _content_views_bytes
    key = id(content)
    hit = _content_views.get(key)
    if hit is not None and hit.content is content:
        _content_views.move_to_end(key)
        return hit.stripped, hit.masked
    if hit is not None:
        del _content_views[key]
        _content_views_bytes -= hit.cost
    stripped = strip_rust_comments(content, preserve_lines=True)
    masked = mask_rust_string_literals_preserve_lines(stripped)
    view = _ContentView(content, stripped, masked)
    if view.cost <= _MAX_BYTES:
        _content_views[key] = view
        _content_views_bytes += view.cost
        while _content_views_bytes > _MAX_BYTES and _content_views:
            _, evicted = _content_views.popitem(last=False)
            _content_views_bytes -= evicted.cost
    return stripped, masked


def stripped_of(content: str) -> str:
    """Memoized-by-identity stripped view for already-loaded content blocks."""
    return masked_views_of(content)[0]


__all__ = [
    "clear_rust_text_cache",
    "masked_views_of",
    "read_rust_masked",
    "read_rust_stripped",
    "read_rust_stripped_lines",
    "read_rust_text",
    "rust_text_views",
    "stripped_of",
]
