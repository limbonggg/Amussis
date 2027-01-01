"""Pass-scoped caches shared by :mod:`amussis.base.runtime_state`.

``PathMemo`` and ``SourceFileCache`` are small in-memory caches whose
invalidation contract follows the scan pass boundary (``enable_file_cache`` /
``disable_file_cache``). They live here so the runtime context module stays
within the module-size convention while keeping the public names importable
from :mod:`amussis.base.runtime_state`.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import threading


_PATH_MEMO_VALUE = str | Path


class PathMemo:
    """Scan-scoped memo for path resolution results.

    Path helpers (``rel``, ``rel_to_project``, ``resolve_path``,
    ``resolve_scan_file``) are called per file by every detector, and each
    call runs ``Path.resolve()`` -- a stat per path component. Memoizing their
    answers removes that repeat work within a pass.

    Invalidation contract
    ---------------------
    Entries are only valid for the pass that produced them, exactly like
    ``FileTextCache``: ``enable_file_cache`` enables the memo and
    ``disable_file_cache`` drops every entry, so nothing survives into the
    next scan or the next ``--by-language`` child. Keys carry the helper name
    and every input that can change the answer (path spelling and the
    effective project/scan root), so two roots can never share an entry even
    inside one pass. ``resolve_scan_file`` also probes existence; a file
    appearing mid-pass is seen on the next pass, not mid-pass, which matches
    the discovery cache it feeds.

    The memo holds small strings/Paths only, bounded by ``max_entries`` with
    least-recently-used eviction, so a pathologically large tree cannot grow
    it without bound.
    """

    def __init__(self, *, max_entries: int = 32_768) -> None:
        self._lock = threading.RLock()
        self._enabled = False
        self.max_entries = max_entries
        self._values: OrderedDict[tuple[str, ...], _PATH_MEMO_VALUE] = OrderedDict()

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def enable(self) -> None:
        with self._lock:
            self._enabled = True
            self._values.clear()

    def disable(self) -> None:
        with self._lock:
            self._enabled = False
            self._values.clear()

    def clear(self) -> None:
        with self._lock:
            self._values.clear()

    def get(self, key: tuple[str, ...]) -> _PATH_MEMO_VALUE | None:
        with self._lock:
            if not self._enabled:
                return None
            value = self._values.get(key)
            if value is not None:
                self._values.move_to_end(key)
            return value

    def put(self, key: tuple[str, ...], value: _PATH_MEMO_VALUE) -> None:
        with self._lock:
            if not self._enabled or self.max_entries <= 0:
                return
            if key not in self._values and len(self._values) >= self.max_entries:
                self._values.popitem(last=False)
            self._values[key] = value
            self._values.move_to_end(key)

    def __len__(self) -> int:
        with self._lock:
            return len(self._values)


class SourceFileCache:
    """Small FIFO cache for source-file discovery results.

    Invalidation contract: an entry is only valid for the scan pass that
    produced it. ``amussis.base.discovery.source`` consults the ambient
    cache only while a pass is open (``enable_file_cache`` /
    ``file_cache_scope``) and clears it on the pass boundaries, so a rescan
    after files were added or removed sees the current tree. Callers that
    inject their own cache own its invalidation.
    """

    def __init__(self, *, max_entries: int) -> None:
        self._lock = threading.RLock()
        self.max_entries = max_entries
        self.values: dict[tuple, tuple[str, ...]] = {}

    def get(self, key: tuple) -> tuple[str, ...] | None:
        with self._lock:
            return self.values.get(key)

    def put(self, key: tuple, value: tuple[str, ...]) -> None:
        with self._lock:
            if key not in self.values and len(self.values) >= self.max_entries:
                self.values.pop(next(iter(self.values)))
            self.values[key] = value

    def clear(self) -> None:
        with self._lock:
            self.values.clear()


__all__ = [
    "PathMemo",
    "SourceFileCache",
]
