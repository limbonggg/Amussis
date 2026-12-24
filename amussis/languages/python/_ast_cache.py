"""Shared AST parse cache for Python detectors.

Every Python detector loops over the same corpus of files and historically
called ``ast.parse`` independently, so a single scan parsed each file once
per detector (~16x per file). The trees produced by ``ast.parse`` are
treated as immutable throughout this codebase (no ``ast.NodeTransformer``,
no ``setattr`` on nodes, no ``fix_missing_locations``/``copy_location``),
so a single parsed ``ast.Module`` can safely be shared by all detectors. The
one deliberate exception is the private walk-cache attribute ``walk_nodes``
stores on a node (see below); it never changes the AST structure.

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
Each ``RuntimeContext`` owns its parse cache (``current_ast_cache``), so
nested or alternate runtime scopes cannot flush each other's working set or
flip each other's admission policy. The cache is byte-budgeted over source
length, the same shape as the tree-sitter ``ParseTreeCache``:
``max_source_bytes`` of source bounds tree retention to ~35x that regardless
of corpus size, and eviction only decides what gets re-parsed -- an evicted
file parses again with an identical tree. A single file larger than the budget
is served but never retained, so one outlier cannot flush the working set.
Inside a scan pass the cache admits until the budget is full and then holds
that subset: a cyclic sweep makes LRU pessimal (each sweep evicts exactly what
the previous one ended with), while a fixed subset keeps hitting on every
sweep. Outside a pass it behaves as an ordinary LRU. Every
``FileTextCache.enable``/``disable`` advances the runtime's pass generation,
so entries from an earlier pass are dropped on the next cache use even when no
access observed the boundary.

``walk_nodes`` stores its cached walk tuple on the root node itself as a
private attribute, so hits return the same tuple in O(1) and the cache dies
with the tree: there is no process-wide weak cache to pin evicted trees or
evict hot entries. Because the tuple includes the root, the attribute and root
form a reference cycle that the garbage collector reclaims once the tree is
unreachable.
"""

from __future__ import annotations

import ast
import threading

from collections import OrderedDict
from dataclasses import dataclass

from amussis.base.runtime_state import (
    RuntimeContext,
    current_runtime_context,
    resolve_runtime_context,
)

# 8 MB of source is ~280 MB of trees at the measured 35x expansion: a real
# reduction from the unbounded corpus retention above while still covering a
# detector's working window, where concurrent phases sweep the same files.
# Cost is ``len(content)`` -- code points, equal to bytes for ASCII source --
# because re-encoding every file just to count bytes would copy the corpus.
_DEFAULT_MAX_SOURCE_BYTES = 8 * 1024 * 1024
_CACHE_INIT_LOCK = threading.Lock()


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

    Admission follows the owning runtime's scope (or the ambient runtime for a
    standalone cache). Inside a scan/review pass
    (``RuntimeContext.cache_enabled``) the corpus is fixed and every detector
    sweeps it repeatedly, so the cache admits until the budget is full and then
    stops: for a cyclic sweep LRU is pessimal -- each sweep starts by evicting
    exactly what the previous one ended with -- while a fixed subset keeps
    yielding hits proportional to budget/corpus on every sweep. Outside a pass
    there is no fixed corpus to exploit, so ordinary LRU keeps the cache
    following whatever is being parsed now. Switching scope or crossing an
    enable/disable pass boundary drops the other policy's or earlier pass's
    entries. Each runtime owns its own cache, so sync only ever applies to
    entries produced by that runtime; ``stats`` is a read-only snapshot.
    """

    def __init__(
        self,
        runtime: RuntimeContext | None = None,
        *,
        max_source_bytes: int = _DEFAULT_MAX_SOURCE_BYTES,
    ) -> None:
        self._runtime = runtime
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
        """Adopt the owning runtime's policy/pass, dropping stale entries."""
        runtime = (
            self._runtime
            if self._runtime is not None
            else current_runtime_context()
        )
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
        """Return the stored counters and bytes without syncing policy."""
        with self._lock:
            return AstCacheStats(
                hits=self._hits,
                misses=self._misses,
                entries=len(self._values),
                source_bytes=self._total_source_bytes,
                max_source_bytes=self.max_source_bytes,
            )


def current_ast_cache(*, runtime: RuntimeContext | None = None) -> _AstParseCache:
    """Return the parse cache owned by the resolved runtime context."""
    resolved_runtime = resolve_runtime_context(runtime)
    cache = resolved_runtime.python_ast_cache
    if isinstance(cache, _AstParseCache):
        return cache
    with _CACHE_INIT_LOCK:
        cache = resolved_runtime.python_ast_cache
        if isinstance(cache, _AstParseCache):
            return cache
        owned_cache = _AstParseCache(resolved_runtime)
        resolved_runtime.python_ast_cache = owned_cache
        return owned_cache


def parse_python_ast(content: str, *, filename: str = "<unknown>") -> ast.Module:
    """Parse Python source into an AST, cached per ``content``.

    The returned tree is identical for identical source regardless of
    ``filename`` (filename only affects ``SyntaxError`` reporting, never the
    tree), so caching on content lets every detector share one parse per file.
    ``SyntaxError`` is not cached; it is re-raised with the caller's filename.
    """
    cache = current_ast_cache()
    tree = cache.get(content)
    if tree is not None:
        return tree
    try:
        tree = ast.parse(content, filename="<cached>")
    except SyntaxError as exc:
        exc.filename = filename
        raise
    cache.put(content, tree)
    return tree


_WALK_NODES_ATTRIBUTE = "_amussis_walk_nodes"


def walk_nodes(tree: ast.AST) -> tuple[ast.AST, ...]:
    """Return the breadth-first node sequence for ``tree`` (``ast.walk`` order).

    Detectors historically called ``ast.walk(tree)`` independently. Because the
    parse cache shares one tree per file, caching the walk on the tree lets
    every detector reuse a single traversal: hits return the same tuple in
    O(1), and the cached tuple dies with the tree. The walk is the deliberate
    exception to this module's no-``setattr`` rule -- a private attribute on
    the node, never a change to its AST fields. It includes the root, so the
    tree and its attribute form a cycle that garbage collection reclaims.
    """
    cached: tuple[ast.AST, ...] | None = getattr(
        tree, _WALK_NODES_ATTRIBUTE, None
    )
    if cached is not None:
        return cached
    nodes = tuple(ast.walk(tree))
    setattr(tree, _WALK_NODES_ATTRIBUTE, nodes)
    return nodes
