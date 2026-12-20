"""Scan-scoped tree-sitter parse tree cache."""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from pathlib import Path
from typing import TYPE_CHECKING

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.paths import get_project_root, is_within
from amussis.base.runtime_state import resolve_runtime_context

if TYPE_CHECKING:
    from amussis.base.runtime_state import RuntimeContext
    from tree_sitter import Tree

logger = logging.getLogger(__name__)

CONTAINMENT_REFUSAL_KIND = "outside_scan_root"

# Byte budget for the parse cache, counted in source bytes. Every entry pins a
# tree costing a multiple of its source bytes on top (the sibling Python AST
# cache measures ~34x), so the budget is half the text cache's 64 MB: 32 MB of
# source bounds the scan's tree retention to a few hundred MB at worst while
# leaving typical repositories (a few MB of source) entirely inside the cache.
_DEFAULT_PARSE_TREE_CACHE_BYTES = 32 * 1024 * 1024


def _resolved_boundary(root: Path | str) -> Path:
    """Resolve the scan root once, when it is bound.

    The containment check resolves both sides anyway; pre-resolving here
    keeps a symlinked scan root stable for the whole pass. A root that cannot
    be resolved is kept lexical so containment fails closed for every read.
    """
    try:
        return Path(root).resolve()
    except (OSError, RuntimeError):
        return Path(root)


class ParseTreeCache:
    """Cache parsed tree-sitter trees during a scan.

    Key: (resolved absolute path, grammar_name) -> (source_bytes, parsed_tree)
    Stores source_bytes so callers can use them without re-reading.

    Capacity invariant
    ------------------
    Retained source bytes are bounded by ``max_bytes``, evicting the
    least-recently-parsed entry the moment a store would cross the budget —
    memory is handed back as the scan's phases advance rather than
    accumulating until ``disable``, and the cache never spans runs: it lives
    only between ``enable`` and ``disable`` of one scan. The byte cost is the
    entry's source length floored at 1, so empty files cannot pile up
    unaccounted. A single file larger than the whole budget is parsed and
    served but never retained: caching it would evict the entire working set
    for one outlier. Eviction only decides what gets re-parsed, never what
    gets returned — an evicted file simply parses again with identical
    results.
    """

    def __init__(
        self,
        runtime: RuntimeContext | None = None,
        *,
        max_bytes: int = _DEFAULT_PARSE_TREE_CACHE_BYTES,
    ) -> None:
        self._runtime = runtime
        self._enabled: bool = False
        self.max_bytes = max_bytes
        self._trees: OrderedDict[tuple[str, str], tuple[bytes, Tree]] = OrderedDict()
        self._sizes: dict[tuple[str, str], int] = {}
        self._total_bytes = 0
        self._resolved: dict[str, str] = {}
        self._read_failures: dict[str, str] = {}
        self._scan_root: Path | None = None
        # Phases run in parallel waves and share this cache through the
        # runtime context, so every mutation below holds one lock (the
        # sibling FileTextCache/SourceFileCache do the same). RLock because
        # ``take_read_failures`` trims while already holding it.
        self._lock = threading.RLock()

    def enable(self, *, root: Path | str | None = None) -> None:
        """Enable the scan-scoped cache, binding the tree the scan reads.

        The scan entrypoint knows its target (``scan --path``); binding it here
        makes containment answer "is this inside the tree being scanned?" rather
        than "is this inside the process CWD?", which would refuse legitimate
        scans of a tree other than the operator's checkout. A ``None`` root
        keeps the direct-API fallback to the project root.
        """
        with self._lock:
            self._enabled = True
            self._trees = OrderedDict()
            self._sizes = {}
            self._total_bytes = 0
            self._resolved = {}
            self._read_failures = {}
            self._scan_root = None if root is None else _resolved_boundary(root)

    def disable(self) -> None:
        with self._lock:
            self._enabled = False
            self._trees = OrderedDict()
            self._sizes = {}
            self._total_bytes = 0
            self._resolved = {}
            self._read_failures = {}
            self._scan_root = None

    def _evict_to_budget(self) -> None:
        with self._lock:
            while self._total_bytes > self.max_bytes and self._trees:
                evicted_key, _entry = self._trees.popitem(last=False)
                self._total_bytes -= self._sizes.pop(evicted_key, 0)

    def trim(self) -> None:
        """Evict least-recently-parsed entries until the byte budget holds.

        Insertion already enforces the budget, so this only bites when the
        budget was lowered mid-scan or an entry bypassed the store path. It
        runs at every phase drain (``take_read_failures``) — the
        between-phases point of a scan — so retention is reconciled to the
        budget there even if it drifted inside a phase.
        """
        with self._lock:
            self._evict_to_budget()

    def _store(self, key: tuple[str, str], source: bytes, tree: Tree) -> None:
        size = max(1, len(source))
        if size > self.max_bytes:
            return
        with self._lock:
            # Two workers can miss the same key, parse it outside the lock
            # and both store it. Subtract the replaced entry first or the
            # byte budget is permanently over-counted (the sibling
            # FileTextCache guards the same way).
            self._total_bytes -= self._sizes.get(key, 0)
            self._trees[key] = (source, tree)
            self._sizes[key] = size
            self._total_bytes += size
            self._evict_to_budget()

    def resolve(self, filepath: str) -> str:
        """Return the absolute path for a discovery key.

        Phases receive paths relative to the project root (``file_paths.rel``),
        which is not the process CWD when the scan targets another tree
        (``--state`` inferring the root, ``AMUSSIS_ROOT``, a subdirectory
        scan). Reading a relative key as-is failed silently and every
        tree-sitter phase reported zero findings.

        Resolution uses the owning runtime's root, so a cache handed to an
        explicit runtime does not silently fall back to the ambient one.
        """
        with self._lock:
            resolved = self._resolved.get(filepath)
        if resolved is None:
            project_root = None if self._runtime is None else self._runtime.project_root
            resolved = resolve_path(filepath, project_root=project_root)
            if self._enabled:
                with self._lock:
                    self._resolved.setdefault(filepath, resolved)
        return resolved

    def _containment_root(self) -> Path:
        """Return the root a read must stay inside.

        The bound scan root wins: it is the tree the current scan reads, which
        need not be the process CWD. Direct API users who never bind one fall
        back to the project root, the same root :meth:`resolve` anchors
        relative keys at, so the boundary and the resolution cannot disagree.
        """
        if self._scan_root is not None:
            return self._scan_root
        return get_project_root(
            project_root=None if self._runtime is None else self._runtime.project_root
        )

    def _record_read_failure(self, resolved: str, kind: str, detail: str) -> None:
        """Record and log one unreadable path, once per drain window."""
        with self._lock:
            is_new = resolved not in self._read_failures
            self._read_failures[resolved] = kind
        # Logging stays outside the lock: a slow stderr must not stall every
        # other phase, and the record is already durable in the cache.
        if is_new:
            logger.warning(
                "Could not read %s for tree-sitter parsing: %s", resolved, detail
            )

    def get_or_parse(
        self, filepath: str, parser, grammar: str
    ) -> tuple[bytes, Tree] | None:
        """Read file and parse, returning (source_bytes, tree). Uses cache if enabled.

        Returns ``None`` for a file that cannot be read and records it in
        ``read_failures()``: callers must be able to tell "nothing to report"
        from "not analysed". A resolved path outside the tree being scanned is
        refused the same way, under ``CONTAINMENT_REFUSAL_KIND`` — resolver
        output comes from repository-controlled import text, so it must never
        make the scanner open an arbitrary path on the operator's machine, and
        the refusal must surface as a coverage gap rather than as a clean file.
        """
        resolved = self.resolve(filepath)
        key = (resolved, grammar)
        with self._lock:
            if self._enabled and key in self._trees:
                self._trees.move_to_end(key)
                return self._trees[key]

        boundary = self._containment_root()
        # Resolution stays caller-side and fails closed: a boundary that
        # cannot be resolved cannot prove a read inside, so it refuses.
        try:
            contained = is_within(Path(resolved).resolve(), Path(boundary).resolve())
        except (OSError, RuntimeError):
            contained = False
        if not contained:
            self._record_read_failure(
                resolved,
                CONTAINMENT_REFUSAL_KIND,
                f"the path resolves outside the scanned tree {boundary}",
            )
            return None

        try:
            source = Path(resolved).read_bytes()
        except OSError as exc:
            self._record_read_failure(resolved, type(exc).__name__, str(exc))
            return None

        tree = parser.parse(source)
        if self._enabled:
            self._store(key, source, tree)
        return source, tree

    def read_failures(self) -> dict[str, str]:
        """Return unreadable files as ``{absolute path: error kind}``."""
        with self._lock:
            return dict(self._read_failures)

    def take_read_failures(self) -> dict[str, str]:
        """Return and clear the recorded read failures."""
        with self._lock:
            failures = self._read_failures
            self._read_failures = {}
            self.trim()
            return failures

def current_parse_tree_cache(
    *, runtime: RuntimeContext | None = None
) -> ParseTreeCache:
    """Return the parse cache owned by the active runtime context."""
    resolved_runtime = resolve_runtime_context(runtime)
    cache = resolved_runtime.treesitter_parse_cache
    if isinstance(cache, ParseTreeCache):
        return cache
    owned_cache = ParseTreeCache(resolved_runtime)
    resolved_runtime.treesitter_parse_cache = owned_cache
    return owned_cache

def get_or_parse_tree(
    filepath: str,
    parser,
    grammar: str,
    *,
    runtime: RuntimeContext | None = None,
) -> tuple[bytes, Tree] | None:
    """Parse a file using the runtime-owned tree cache."""
    return current_parse_tree_cache(runtime=runtime).get_or_parse(
        filepath,
        parser,
        grammar,
    )

def enable_parse_cache(
    *, runtime: RuntimeContext | None = None, root: Path | str | None = None
) -> None:
    """Enable the scan-scoped cache, optionally binding the scanned tree."""
    current_parse_tree_cache(runtime=runtime).enable(root=root)

def disable_parse_cache(*, runtime: RuntimeContext | None = None) -> None:
    """Disable parse tree cache and free memory."""
    current_parse_tree_cache(runtime=runtime).disable()

def is_parse_cache_enabled(*, runtime: RuntimeContext | None = None) -> bool:
    """Check if parse cache is currently enabled."""
    return current_parse_tree_cache(runtime=runtime)._enabled

__all__ = [
    "CONTAINMENT_REFUSAL_KIND",
    "ParseTreeCache",
    "current_parse_tree_cache",
    "disable_parse_cache",
    "enable_parse_cache",
    "get_or_parse_tree",
    "is_parse_cache_enabled",
]
