"""Runtime state model for exclusions and in-memory caches."""

from __future__ import annotations

import errno
import itertools
import os
import stat
import threading
import time

from collections import OrderedDict
from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

_MAX_READ_BYTES = 64 * 1024 * 1024

# Global monotonic ids for scan pass boundaries: FileTextCache.enable/disable
# are the pass boundary, and caches keyed on runtime state compare the id so a
# boundary clears them even when no lookup observed the transition.
_PASS_GENERATIONS = itertools.count(1)

# Byte budget for FileTextCache. Text is the whole retention cost here (no
# tree/object graph rides along), so the budget can match the per-read ceiling:
# a scan touching more source than one maximum-sized read still gets cache
# hits inside its working window, and a 10k-file corpus stops pinning ~200 MB.
_DEFAULT_FILE_TEXT_CACHE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class FileTextReadResult:
    """Structured text-read outcome for cached file access."""

    content: str | None
    error_kind: str | None = None

    @property
    def ok(self) -> bool:
        return self.error_kind is None


class FileTextCache:
    """Optional read-through file-text cache used by scan/review passes.

    Capacity invariant
    ------------------
    Retained text is bounded by ``max_bytes`` of source bytes, evicting the
    least-recently-read entry the moment a store would cross the budget — so
    memory is handed back as scan/review passes advance instead of
    accumulating until ``disable``. The byte cost is ``st_size`` (already
    measured by the read guard) floored at 1, so empty files and error
    entries cannot pile up unaccounted. A single entry larger than the whole
    budget is served but never retained: caching it would evict the entire
    working set for one outlier. Eviction only decides what gets re-read,
    never what gets returned — ``read_result`` yields the same outcome for a
    cached, evicted, or never-stored path.
    """

    def __init__(
        self,
        runtime: RuntimeContext | None = None,
        *,
        max_bytes: int = _DEFAULT_FILE_TEXT_CACHE_BYTES,
    ) -> None:
        self._lock = threading.RLock()
        self._runtime = runtime
        self._enabled = False
        self._pass_generation = 0
        self.max_bytes = max_bytes
        self._values: OrderedDict[str, FileTextReadResult] = OrderedDict()
        self._sizes: dict[str, int] = {}
        self._total_bytes = 0
        self._local = threading.local()

    def bind_runtime(self, runtime: RuntimeContext) -> None:
        """Record the owning runtime so relative keys anchor at its root."""
        with self._lock:
            self._runtime = runtime

    def _resolve(self, filepath: str, project_root: Path | str | None) -> str:
        """Return the absolute path for a (possibly project-relative) key.

        Discovery keys are relative to the project root, which is not the
        process CWD when a scan targets another tree (``--state`` inferring
        the root, ``AMUSSIS_ROOT``, a subdirectory scan). ``read_file_text``
        supplies the owning runtime's root explicitly; a direct call falls
        back to the bound runtime's root, then to the legacy CWD spelling.
        Absolute paths pass through untouched.
        """
        p = Path(filepath)
        if p.is_absolute():
            return str(p)
        root = project_root
        if root is None and self._runtime is not None:
            root = self._runtime.project_root
        if root is None:
            return str(p)
        return str((Path(root) / p).resolve())

    def _reset_entries(self) -> None:
        self._values.clear()
        self._sizes.clear()
        self._total_bytes = 0

    @property
    def pass_generation(self) -> int:
        """Monotonic id of the current enable/disable pass generation."""
        with self._lock:
            return self._pass_generation

    def enable(self) -> None:
        # The file-text cache's enable/disable pair is the scan pass boundary
        # (``enable_file_cache`` / ``disable_file_cache``), so the path memo
        # follows it: a pass starts with no resolved paths and ends with none.
        with self._lock:
            self._enabled = True
            self._pass_generation = next(_PASS_GENERATIONS)
            self._reset_entries()
            self._local = threading.local()
            runtime = self._runtime
        if runtime is not None:
            runtime.path_memo.enable()

    def disable(self) -> None:
        with self._lock:
            self._enabled = False
            self._pass_generation = next(_PASS_GENERATIONS)
            self._reset_entries()
            self._local = threading.local()
            runtime = self._runtime
        if runtime is not None:
            runtime.path_memo.disable()

    def _evict_to_budget(self) -> None:
        while self._total_bytes > self.max_bytes and self._values:
            evicted_key, _result = self._values.popitem(last=False)
            self._total_bytes -= self._sizes.pop(evicted_key, 0)

    def _store(self, filepath: str, result: FileTextReadResult, size: int) -> None:
        if size > self.max_bytes:
            return
        if filepath in self._sizes:
            self._total_bytes -= self._sizes[filepath]
        self._values[filepath] = result
        self._values.move_to_end(filepath)
        self._sizes[filepath] = size
        self._total_bytes += size
        self._evict_to_budget()

    def read_result(
        self, filepath: str, *, project_root: Path | str | None = None
    ) -> FileTextReadResult:
        with self._lock:
            if self._enabled and filepath in self._values:
                result = self._values[filepath]
                self._values.move_to_end(filepath)
                self._local.last_result = (filepath, result)
                return result
            root = (
                project_root
                if project_root is not None
                else (self._runtime.project_root if self._runtime is not None else None)
            )

        target = self._resolve(filepath, root)

        try:
            st = os.stat(target)
            if not stat.S_ISREG(st.st_mode):
                raise OSError(errno.EINVAL, "refusing non-regular file", str(target))
            if st.st_size > _MAX_READ_BYTES:
                raise OSError(errno.EFBIG, "exceeds the text-read budget", str(target))
            result = FileTextReadResult(
                content=Path(target).read_text(
                    errors="replace"
                ),
                error_kind=None,
            )
            size = max(1, st.st_size)
        except OSError as exc:
            result = FileTextReadResult(content=None, error_kind=exc.__class__.__name__)
            size = 1
        with self._lock:
            self._local.last_result = (filepath, result)
            if self._enabled:
                self._store(filepath, result, size)
        return result

    def read(
        self, filepath: str, *, project_root: Path | str | None = None
    ) -> str | None:
        return self.read_result(filepath, project_root=project_root).content

    def last_error_kind(self, filepath: str) -> str | None:
        with self._lock:
            last_result = getattr(self._local, "last_result", None)
            if last_result and last_result[0] == filepath:
                return last_result[1].error_kind
            if self._enabled and filepath in self._values:
                return self._values[filepath].error_kind
            return None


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


@dataclass
class RuntimeContext:
    """Mutable runtime container for exclusion and cache state."""

    exclusions: tuple[str, ...] = ()
    project_root: Path | None = None
    plan_file: Path | None = None
    query_file: Path | None = None
    file_text_cache: FileTextCache = field(default_factory=FileTextCache)
    path_memo: PathMemo = field(default_factory=PathMemo)
    cache_enabled: bool = False
    treesitter_parse_cache: object | None = None
    python_ast_cache: object | None = None
    source_file_cache: SourceFileCache = field(
        default_factory=lambda: SourceFileCache(max_entries=16)
    )
    respect_gitignore: bool = True
    gitignore_cache: dict[str, frozenset[str] | None] = field(default_factory=dict)
    gitignore_cache_lock: threading.RLock = field(
        default_factory=threading.RLock, repr=False, compare=False
    )
    child_process_deadline: float | None = None
    # Operator tool-execution consent for --untrusted-project mode.
    # ``None`` means no command runtime has established a decision yet
    # (legacy/direct callers; the gate treats it as trusted), while
    # ``False`` is an established trusted decision. The distinction is
    # what lets a by-language child sweep keep the top-level decision
    # instead of re-deriving (and possibly resetting) it per language.
    untrusted_project: bool | None = None
    allowed_tool_capabilities: frozenset[str] = frozenset()
    scoped_files: frozenset[str] | None = None

    def remaining_child_process_seconds(
        self, *, now: float | None = None
    ) -> float | None:
        """Seconds left before the scan child-process deadline, if one is set."""
        if self.child_process_deadline is None:
            return None
        return self.child_process_deadline - (
            time.monotonic() if now is None else now
        )

    def clear_gitignore_cache(self) -> None:
        """Clear gitignore cache entries under its lock."""
        with self.gitignore_cache_lock:
            self.gitignore_cache.clear()

    def __post_init__(self) -> None:
        if isinstance(self.file_text_cache, FileTextCache):
            self.file_text_cache.bind_runtime(self)


def gitignore_cache_key(root: Path) -> str:
    """Cache key for *root*'s entry in ``RuntimeContext.gitignore_cache``.

    The resolved spelling, so aliases of one scan root (symlinks, ``.``
    segments) share a single classification; the lexical spelling when
    resolution itself fails.
    """
    try:
        return str(root.resolve())
    except (OSError, RuntimeError):
        return str(root)


_PROCESS_RUNTIME_CONTEXT = RuntimeContext()
_RUNTIME_CONTEXT: ContextVar[RuntimeContext | None] = ContextVar(
    "amussis_runtime_context",
    default=None,
)


def make_runtime_context(
    *,
    source_file_cache_max_entries: int = 16,
    untrusted_project: bool | None = None,
    allowed_tool_capabilities: Iterable[str] = (),
) -> RuntimeContext:
    """Create an isolated runtime context."""
    return RuntimeContext(
        source_file_cache=SourceFileCache(max_entries=source_file_cache_max_entries),
        untrusted_project=untrusted_project,
        allowed_tool_capabilities=frozenset(allowed_tool_capabilities),
    )


def current_runtime_context() -> RuntimeContext:
    """Return the active runtime context (or process fallback)."""
    runtime = _RUNTIME_CONTEXT.get()
    if runtime is not None:
        return runtime
    return _PROCESS_RUNTIME_CONTEXT


def resolve_runtime_context(runtime: RuntimeContext | None = None) -> RuntimeContext:
    """Resolve an explicit runtime context or fall back to ambient context."""
    if runtime is not None:
        return runtime
    return current_runtime_context()


class ChildProcessDeadlineExceeded(TimeoutError):
    """The scan child-process deadline was exhausted before a spawn."""


def cap_child_process_timeout(
    timeout: float, *, runtime: RuntimeContext | None = None
) -> float:
    """Cap *timeout* to the remaining scan child-process budget.

    Raises :class:`ChildProcessDeadlineExceeded` when the budget is
    already exhausted; with no deadline set, *timeout* passes through.
    """
    remaining = resolve_runtime_context(runtime).remaining_child_process_seconds()
    if remaining is None:
        return timeout
    if remaining <= 0:
        raise ChildProcessDeadlineExceeded(
            "scan child-process deadline exhausted"
        )
    return min(timeout, remaining)


@contextmanager
def runtime_scope(runtime: RuntimeContext | None = None):
    """Run code with an isolated runtime context."""
    active = runtime or make_runtime_context()
    token = _RUNTIME_CONTEXT.set(active)
    try:
        yield active
    finally:
        _RUNTIME_CONTEXT.reset(token)




@contextmanager
def scoped_files_scope(
    files: Iterable[str] | None,
    *,
    runtime: RuntimeContext | None = None,
):
    """Temporarily restrict source-file discovery to *files* (project-relative POSIX paths)."""
    active = resolve_runtime_context(runtime)
    previous = active.scoped_files
    if files is None:
        normalized: frozenset[str] | None = None
    else:
        normalized = frozenset(
            cleaned
            for item in files
            if isinstance(item, str)
            and (cleaned := item.replace("\\", "/").removeprefix("./"))
        )
    active.scoped_files = normalized
    active.source_file_cache.clear()
    try:
        yield normalized
    finally:
        active.scoped_files = previous
        active.source_file_cache.clear()


__all__ = [
    "ChildProcessDeadlineExceeded",
    "FileTextReadResult",
    "FileTextCache",
    "PathMemo",
    "RuntimeContext",
    "SourceFileCache",
    "cap_child_process_timeout",
    "current_runtime_context",
    "gitignore_cache_key",
    "make_runtime_context",
    "resolve_runtime_context",
    "runtime_scope",
    "scoped_files_scope",
]
