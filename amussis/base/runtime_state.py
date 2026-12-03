"""Runtime state model for exclusions and in-memory caches."""

from __future__ import annotations

import errno
import os
import stat

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

_MAX_READ_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class FileTextReadResult:
    """Structured text-read outcome for cached file access."""

    content: str | None
    error_kind: str | None = None

    @property
    def ok(self) -> bool:
        return self.error_kind is None


class FileTextCache:
    """Optional read-through file-text cache used by scan/review passes."""

    def __init__(self, runtime: RuntimeContext | None = None) -> None:
        self._runtime = runtime
        self._enabled = False
        self._values: dict[str, FileTextReadResult] = {}
        self._last_result: tuple[str, FileTextReadResult] | None = None

    def bind_runtime(self, runtime: RuntimeContext) -> None:
        """Record the owning runtime so relative keys anchor at its root."""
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

    def enable(self) -> None:
        self._enabled = True
        self._values.clear()
        self._last_result = None

    def disable(self) -> None:
        self._enabled = False
        self._values.clear()
        self._last_result = None

    def read_result(
        self, filepath: str, *, project_root: Path | str | None = None
    ) -> FileTextReadResult:
        if self._enabled and filepath in self._values:
            result = self._values[filepath]
            self._last_result = (filepath, result)
            return result

        try:
            target = self._resolve(filepath, project_root)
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
        except OSError as exc:
            result = FileTextReadResult(content=None, error_kind=exc.__class__.__name__)
        self._last_result = (filepath, result)
        if self._enabled:
            self._values[filepath] = result
        return result

    def read(
        self, filepath: str, *, project_root: Path | str | None = None
    ) -> str | None:
        return self.read_result(filepath, project_root=project_root).content

    def last_error_kind(self, filepath: str) -> str | None:
        if self._last_result and self._last_result[0] == filepath:
            return self._last_result[1].error_kind
        if self._enabled and filepath in self._values:
            return self._values[filepath].error_kind
        return None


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
        self.max_entries = max_entries
        self.values: dict[tuple, tuple[str, ...]] = {}

    def get(self, key: tuple) -> tuple[str, ...] | None:
        return self.values.get(key)

    def put(self, key: tuple, value: tuple[str, ...]) -> None:
        if len(self.values) >= self.max_entries:
            self.values.pop(next(iter(self.values)))
        self.values[key] = value

    def clear(self) -> None:
        self.values.clear()


@dataclass
class RuntimeContext:
    """Mutable runtime container for exclusion and cache state."""

    exclusions: tuple[str, ...] = ()
    project_root: Path | None = None
    plan_file: Path | None = None
    query_file: Path | None = None
    file_text_cache: FileTextCache = field(default_factory=FileTextCache)
    cache_enabled: bool = False
    treesitter_parse_cache: object | None = None
    source_file_cache: SourceFileCache = field(
        default_factory=lambda: SourceFileCache(max_entries=16)
    )

    def __post_init__(self) -> None:
        if isinstance(self.file_text_cache, FileTextCache):
            self.file_text_cache.bind_runtime(self)


_PROCESS_RUNTIME_CONTEXT = RuntimeContext()
_RUNTIME_CONTEXT: ContextVar[RuntimeContext | None] = ContextVar(
    "amussis_runtime_context",
    default=None,
)


def make_runtime_context(*, source_file_cache_max_entries: int = 16) -> RuntimeContext:
    """Create an isolated runtime context."""
    return RuntimeContext(
        source_file_cache=SourceFileCache(max_entries=source_file_cache_max_entries)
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


@contextmanager
def runtime_scope(runtime: RuntimeContext | None = None):
    """Run code with an isolated runtime context."""
    active = runtime or make_runtime_context()
    token = _RUNTIME_CONTEXT.set(active)
    try:
        yield active
    finally:
        _RUNTIME_CONTEXT.reset(token)


__all__ = [
    "FileTextReadResult",
    "FileTextCache",
    "RuntimeContext",
    "SourceFileCache",
    "current_runtime_context",
    "make_runtime_context",
    "resolve_runtime_context",
    "runtime_scope",
]
