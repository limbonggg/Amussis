"""Shared AST parse cache for Python detectors.

Every Python detector loops over the same corpus of files and historically
called ``ast.parse`` independently, so a single scan parsed each file once
per detector (~16x per file). The trees produced by ``ast.parse`` are
treated as immutable throughout this codebase (no ``ast.NodeTransformer``,
no ``setattr`` on nodes, no ``fix_missing_locations``/``copy_location``),
so a single parsed ``ast.Module`` can safely be shared by all detectors.

Caching on ``content`` alone deduplicates parses across detectors: the parsed
tree never stores ``filename`` (it only affects ``SyntaxError`` text), so
identical source shares one tree regardless of the caller's path spelling.
``SyntaxError`` is not cached; ``parse_python_ast`` re-raises it with the
caller's ``filename`` so each detector keeps accurate error reporting.

Memory budget
-------------
A parsed tree costs roughly 35x its source bytes (measured on this
repository: 3.4 MB of source retained 121 MB of trees), so an entry count is
the wrong cap: the previous 4096-entry ``lru_cache`` held whole corpora and
reached 930 MB RSS for a 22 MB corpus, with ~1.8 GB projected at 10k files.
``_PARSE_CACHE`` is therefore byte-budgeted over source length, the same
shape as the tree-sitter ``ParseTreeCache``: ``max_source_bytes`` of source
bounds tree retention to ~35x that regardless of corpus size, and eviction
only decides what gets re-parsed -- an evicted file parses again with an
identical tree. A single file larger than the budget is served but never
retained, so one outlier cannot flush the working set. Inside a scan pass the
cache admits until the budget is full and then holds that subset: a cyclic
sweep makes LRU pessimal (each sweep evicts exactly what the previous one
ended with), while a fixed subset keeps hitting on every sweep. Outside a
pass it behaves as an ordinary LRU. Every ``FileTextCache.enable``/``disable``
advances the runtime's pass generation, so entries from an earlier pass are
dropped on the next cache use even when no access observed the boundary.

The ``walk_nodes`` cache is keyed by tree identity, so it used to be able to
pin a tree the parse cache had already evicted: once evicted, the walk entry
was unreachable but still held the whole tree alive. It now stores only the
descendants (never the root) in weakly keyed entries, reattaching the root on
read: when the tree dies its walk entry dies with it, so the walk cache can
never keep a tree alive.
"""

from __future__ import annotations

import ast
import threading
import weakref

from collections import OrderedDict
from dataclasses import dataclass

from amussis.base.runtime_state import current_runtime_context

# 8 MB of source is ~280 MB of trees at the measured 35x expansion: a real
# reduction from the unbounded corpus retention above while still covering a
# detector's working window, where concurrent phases sweep the same files.
# Cost is ``len(content)`` -- code points, equal to bytes for ASCII source --
# because re-encoding every file just to count bytes would copy the corpus.
_DEFAULT_MAX_SOURCE_BYTES = 8 * 1024 * 1024

# Walk entries hold node tuples (about 1x their source bytes) and are dropped
# with their tree; the cap bounds live trees by evicting the oldest entry, so
# a long pass keeps caching new walks instead of refusing every later insert.
_WALK_CACHE_MAX_ENTRIES = 8192

FUNCTION_NODES: tuple[type[ast.AST], ...] = (ast.FunctionDef, ast.AsyncFunctionDef)
FUNCTION_OR_CLASS_NODES: tuple[type[ast.AST], ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
)
FUNCTION_OR_LAMBDA_NODES: tuple[type[ast.AST], ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
)
SCOPE_NODES: tuple[type[ast.AST], ...] = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Lambda,
)
IMPORT_NODES: tuple[type[ast.AST], ...] = (ast.Import, ast.ImportFrom)


@dataclass(frozen=True)
class AstCacheStats:
    """Point-in-time counters for the parse cache."""

    hits: int
    misses: int
    entries: int
    source_bytes: int
    max_source_bytes: int


class _AstParseCache:
    """Byte-budgeted cache of parsed modules, keyed by source content.

    Admission follows the ambient scope. Inside a scan/review pass
    (``RuntimeContext.cache_enabled``) the corpus is fixed and every detector
    sweeps it repeatedly, so the cache admits until the budget is full and then
    stops: for a cyclic sweep LRU is pessimal -- each sweep starts by evicting
    exactly what the previous one ended with -- while a fixed subset keeps
    yielding hits proportional to budget/corpus on every sweep. Outside a pass
    there is no fixed corpus to exploit, so ordinary LRU keeps the cache
    following whatever is being parsed now. Switching scope or crossing an
    enable/disable pass boundary drops the other policy's or earlier pass's
    entries.
    """

    def __init__(self, *, max_source_bytes: int = _DEFAULT_MAX_SOURCE_BYTES) -> None:
        self.max_source_bytes = max_source_bytes
        self._lock = threading.RLock()
        self._values: OrderedDict[str, ast.Module] = OrderedDict()
        self._sizes: dict[str, int] = {}
        self._total_source_bytes = 0
        self._hits = 0
        self._misses = 0
        self._static = False
        self._pass_generation = -1

    def _sync_policy(self) -> bool:
        """Adopt the ambient policy/pass, dropping entries from another one."""
        runtime = current_runtime_context()
        static = runtime.cache_enabled
        pass_generation = runtime.file_text_cache.pass_generation
        if static != self._static or pass_generation != self._pass_generation:
            self._static = static
            self._pass_generation = pass_generation
            self._values.clear()
            self._sizes.clear()
            self._total_source_bytes = 0
        return static

    def get(self, content: str) -> ast.Module | None:
        with self._lock:
            self._sync_policy()
            tree = self._values.get(content)
            if tree is None:
                self._misses += 1
                return None
            if not self._static:
                self._values.move_to_end(content)
            self._hits += 1
            return tree

    def put(self, content: str, tree: ast.Module) -> None:
        size = max(1, len(content))
        if size > self.max_source_bytes:
            return
        with self._lock:
            static = self._sync_policy()
            if content not in self._values and static:
                if self._total_source_bytes + size > self.max_source_bytes:
                    return
            # Two threads can miss the same content, parse outside the lock and
            # both store it; subtract the replaced entry first or the budget is
            # permanently over-counted.
            self._total_source_bytes -= self._sizes.get(content, 0)
            self._values[content] = tree
            self._sizes[content] = size
            self._total_source_bytes += size
            while (
                self._total_source_bytes > self.max_source_bytes and self._values
            ):
                evicted, _tree = self._values.popitem(last=False)
                self._total_source_bytes -= self._sizes.pop(evicted, 0)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()
            self._sizes.clear()
            self._total_source_bytes = 0
            self._hits = 0
            self._misses = 0

    def stats(self) -> AstCacheStats:
        with self._lock:
            self._sync_policy()
            return AstCacheStats(
                hits=self._hits,
                misses=self._misses,
                entries=len(self._values),
                source_bytes=self._total_source_bytes,
                max_source_bytes=self.max_source_bytes,
            )


_PARSE_CACHE = _AstParseCache()


def parse_python_ast(content: str, *, filename: str = "<unknown>") -> ast.Module:
    """Parse Python source into an AST, cached per ``content``.

    The returned tree is identical for identical source regardless of
    ``filename`` (filename only affects ``SyntaxError`` reporting, never the
    tree), so caching on content lets every detector share one parse per file.
    ``SyntaxError`` is not cached; it is re-raised with the caller's filename.
    """
    tree = _PARSE_CACHE.get(content)
    if tree is not None:
        return tree
    try:
        tree = ast.parse(content, filename="<cached>")
    except SyntaxError as exc:
        exc.filename = filename
        raise
    _PARSE_CACHE.put(content, tree)
    return tree


_WALK_CACHE: weakref.WeakKeyDictionary[ast.AST, tuple[ast.AST, ...]] = (
    weakref.WeakKeyDictionary()
)
_WALK_CACHE_LOCK = threading.Lock()


def walk_nodes(tree: ast.AST) -> tuple[ast.AST, ...]:
    """Return the breadth-first node sequence for ``tree`` (``ast.walk`` order).

    Detectors historically called ``ast.walk(tree)`` independently. Because the
    parse cache shares one tree per file, caching the walk lets every detector
    reuse a single traversal. Entries hold descendants only and are weakly
    keyed: the root is reattached on read, so a cached walk can never pin the
    tree it was derived from.
    """
    with _WALK_CACHE_LOCK:
        cached = _WALK_CACHE.get(tree)
    if cached is not None:
        return (tree, *cached)
    nodes = tuple(ast.walk(tree))
    with _WALK_CACHE_LOCK:
        if _WALK_CACHE_MAX_ENTRIES > 0:
            if tree not in _WALK_CACHE:
                while (
                    len(_WALK_CACHE) >= _WALK_CACHE_MAX_ENTRIES and _WALK_CACHE
                ):
                    _WALK_CACHE.pop(next(iter(_WALK_CACHE)), None)
            _WALK_CACHE[tree] = nodes[1:]
    return nodes
