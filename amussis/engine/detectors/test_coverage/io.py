"""Shared file-read contract helpers for test-coverage detection."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_scan_file
from amussis.base.discovery.paths import get_project_root, is_within
from amussis.base.output.fallbacks import log_best_effort_failure, warn_best_effort

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CoverageFileReadResult:
    """Typed file-read outcome for test-coverage heuristics/metrics."""

    ok: bool
    content: str
    error_kind: str | None = None
    error_message: str | None = None


@dataclass
class CoverageReadLoss:
    """The coverage population a scan read, and the part of it it could not.

    ``attempted`` holds every distinct file the heuristics tried to read and
    ``failures`` the ones that refused (keyed by path, valued by error kind).
    A scan that read only part of its population has a *partial* measurement,
    and a partial measurement that reports itself as a full one is the silent
    loss this ledger exists to expose.
    """

    attempted: set[str] = field(default_factory=set)
    failures: dict[str, str] = field(default_factory=dict)

    @property
    def unreadable_count(self) -> int:
        """How many files of the population refused to be read."""
        return len(self.failures)

    @property
    def confidence(self) -> float:
        """The share of the population that was actually read."""
        if not self.attempted:
            return 1.0
        read = len(self.attempted) - self.unreadable_count
        return round(max(read, 0) / len(self.attempted), 2)


_ACTIVE_READ_LOSS: ContextVar[CoverageReadLoss | None] = ContextVar(
    "amussis_coverage_read_loss", default=None
)


@contextmanager
def track_coverage_read_loss() -> Iterator[CoverageReadLoss]:
    """Record every coverage read attempt made inside the block.

    ``read_coverage_file`` is called deep inside the heuristics, which have no
    channel to the scan's coverage report; this scope is that channel.  The
    scan drains the ledger into its own coverage record, so a file the scan
    could not read lowers the reported coverage confidence instead of quietly
    shrinking the measured population.
    """
    loss = CoverageReadLoss()
    token = _ACTIVE_READ_LOSS.set(loss)
    try:
        yield loss
    finally:
        _ACTIVE_READ_LOSS.reset(token)


@lru_cache(maxsize=None)
def _warn_read_failure_once(context: str, filepath: str, error_kind: str) -> None:
    """Emit one best-effort warning per unique context/path/error tuple."""
    warn_best_effort(
        f"Could not read file for test coverage ({context}): {filepath} [{error_kind}]"
    )


_ACTIVE_READ_STORE: ContextVar[dict[str, CoverageFileReadResult] | None] = ContextVar(
    "amussis_coverage_read_store", default=None
)

_ACTIVE_PASS_READERS: ContextVar[dict[str, Callable[[str], str | None]] | None] = (
    ContextVar("amussis_coverage_pass_readers", default=None)
)

@contextmanager
def coverage_read_scope() -> Iterator[None]:
    """Serve every ``read_coverage_file`` inside the block from one store.

    One coverage pass asks the same question about the same file from several
    heuristics — loc, testable logic, inline tests, import parsing, quality —
    and on the code before this store that re-read a no-tests file six times
    and a tested pair five-plus-three times.  The store holds each file's
    outcome, success or failure, for the pass, so each physical file is read
    at most once per pass.  The store lives and dies with this block: a file
    rewritten between sequential passes is re-read by the next pass, and reads
    outside a detector pass are never cached.

    The block also owns the per-context reader registry, so the readers handed
    out by :func:`pass_reader` are stable for exactly this pass and vanish
    with it — no cross-pass leak.
    """
    store: dict[str, CoverageFileReadResult] = {}
    readers: dict[str, Callable[[str], str | None]] = {}
    token = _ACTIVE_READ_STORE.set(store)
    readers_token = _ACTIVE_PASS_READERS.set(readers)
    try:
        yield
    finally:
        _ACTIVE_READ_STORE.reset(token)
        _ACTIVE_PASS_READERS.reset(readers_token)

class _StoredReadFailure(Exception):
    """Replay of a stored read failure, for the per-call diagnostic log.

    A store hit re-serves the stored failure to every heuristic that asks, and
    each ask still logs and warns under its own context.  The log renders the
    message with ``%s``, so a lightweight exception carrying the stored message
    reproduces the exact line a fresh read would have logged — without pinning
    the original traceback in memory for the whole pass.
    """

def _confinement_failure(
    filepath: str, path: Path
) -> CoverageFileReadResult | None:
    """Refuse a project-relative alias whose real target leaves the project root.

    The coverage population is keyed by project-root-relative paths. A
    repository that ships ``tests -> /outside`` makes such an alias resolve
    outside the scanned tree, which would turn this read into an outside-file
    read primitive and a path/count side channel. Containment is judged on
    the resolved target, so a symlink cannot widen it.

    Absolute paths are caller-supplied (tests, direct API use) and are not
    repository-controlled aliases, so they are not re-bounded here; only the
    relative alias form the repository can influence is confined.
    """
    if Path(filepath).is_absolute():
        return None
    try:
        within = is_within(path, get_project_root())
    except (OSError, RuntimeError, ValueError):
        within = False
    if within:
        return None
    logger.debug("coverage read refused for path outside the project root")
    return CoverageFileReadResult(
        ok=False,
        content="",
        error_kind="PathOutsideProject",
        error_message="resolved path leaves the project root",
    )


def _load_coverage_result(path: Path) -> CoverageFileReadResult:
    try:
        return CoverageFileReadResult(
            ok=True, content=path.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError) as exc:
        return CoverageFileReadResult(
            ok=False,
            content="",
            error_kind=exc.__class__.__name__,
            error_message=str(exc),
        )


def _cached_or_read_coverage(
    path: Path,
    key: str,
    store: dict[str, CoverageFileReadResult] | None,
) -> CoverageFileReadResult:
    cached = store.get(key) if store is not None else None
    if cached is not None:
        return cached
    result = _load_coverage_result(path)
    if store is not None:
        store[key] = result
    return result


def _record_coverage_read_result(
    loss: CoverageReadLoss | None,
    key: str,
    result: CoverageFileReadResult,
    *,
    filepath: str,
    context: str,
) -> None:
    if loss is not None and not result.ok:
        loss.failures[key] = result.error_kind or "unreadable"
    if not result.ok:
        log_best_effort_failure(
            logger,
            f"{context} read {filepath}",
            _StoredReadFailure(
                result.error_message or result.error_kind or "unreadable"
            ),
        )
        _warn_read_failure_once(context, filepath, result.error_kind)


def read_coverage_file(
    filepath: str,
    *,
    context: str,
) -> CoverageFileReadResult:
    """Read a source file and emit one best-effort warning per context/path.

    The path is resolved against the *project root*, not the process working
    directory.  The coverage population is keyed by project-root-relative paths
    (the discovery contract), so resolving them against the CWD made the same
    scan read every file in one directory and none of them in another: the
    test-coverage dimension silently disappeared from the score and the
    overall score rose with it.

    Inside a :func:`coverage_read_scope` (one ``detect_test_coverage`` pass)
    the resolved path is read at most once: its outcome, success or failure,
    is re-served to every later ask in the same pass.  Each ask still records
    itself in the read-loss ledger and still logs and warns under its own
    context, stored failure or not.
    """
    path = resolve_scan_file(filepath)
    key = str(path)
    loss = _ACTIVE_READ_LOSS.get()
    if loss is not None:
        loss.attempted.add(key)
    store = _ACTIVE_READ_STORE.get()
    result = _confinement_failure(filepath, path) or _cached_or_read_coverage(
        path, key, store
    )
    _record_coverage_read_result(
        loss,
        key,
        result,
        filepath=filepath,
        context=context,
    )
    return result


def _make_pass_reader(context: str) -> Callable[[str], str | None]:
    def read_text_fn(filepath: str) -> str | None:
        result = read_coverage_file(filepath, context=context)
        return result.content if result.ok else None

    return read_text_fn

def pass_reader(context: str) -> Callable[[str], str | None]:
    """Return a ``read_text_fn`` adapter backed by the pass-scoped read store.

    Detector call sites inject this into the language hooks that physically
    read files (``resolve_barrel_reexports``, ``resolve_import_spec``,
    ``expand_direct_test_targets``, ``promote_owner_covered_files``). The
    adapter funnels each read for ``context`` through
    :func:`read_coverage_file`, so the pass store — not the hook — dedups
    physical reads, keeps the per-context log/warning semantics, and books the
    read-loss ledger. A stored failure surfaces as ``None`` content, which the
    hook treats like its own read failure.

    Inside an active :func:`coverage_read_scope` the adapter is memoized per
    context, so every call site of one pass shares a single reader object —
    the identity language-hook caches key on. Outside a pass a fresh adapter
    is returned (reads stay live there, nothing to scope a cache to).
    """
    registry = _ACTIVE_PASS_READERS.get()
    if registry is None:
        return _make_pass_reader(context)
    reader = registry.get(context)
    if reader is None:
        reader = _make_pass_reader(context)
        registry[context] = reader
    return reader

@lru_cache(maxsize=None)
def accepts_read_text_fn(hook: object) -> bool:
    """Whether a language hook takes the optional ``read_text_fn`` keyword.

    Hooks written before the pass-scoped reader keep their direct-read
    behavior: when this is False the call site omits the keyword instead of
    guessing at a signature and tripping a ``TypeError`` that the hook's own
    error handling would then misreport. Memoized per hook object: the hooks
    are stable module-level functions and a pass resolves a spec per import,
    so ``inspect.signature`` would otherwise run on every spec.
    """
    if not callable(hook):
        return False
    try:
        return "read_text_fn" in inspect.signature(hook).parameters
    except (TypeError, ValueError):
        return False

def clear_coverage_read_warning_cache_for_tests() -> None:
    """Test helper to reset warning de-duplication state."""
    _warn_read_failure_once.cache_clear()


__all__ = [
    "CoverageFileReadResult",
    "CoverageReadLoss",
    "accepts_read_text_fn",
    "clear_coverage_read_warning_cache_for_tests",
    "coverage_read_scope",
    "pass_reader",
    "read_coverage_file",
    "track_coverage_read_loss",
]
