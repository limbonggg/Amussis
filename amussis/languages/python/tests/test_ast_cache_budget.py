"""Byte-budgeted runtime parse cache and node-local walk cache for Python ASTs.

The parse cache is keyed on source content, so its cost is tree memory (about
35x source bytes), not entry count: the budget is enforced in source bytes and
eviction only decides what gets re-parsed. Each runtime context owns an
isolated cache. The walk cache stores the full walk tuple on the tree node
itself, so hits return the same tuple and the cache dies with the tree.
"""

from __future__ import annotations

import ast
import gc
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest

from amussis.base.discovery.source import disable_file_cache, enable_file_cache
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python import _ast_cache
from amussis.languages.python._ast_cache import _AstParseCache


@pytest.fixture(autouse=True)
def _fresh_caches():
    _ast_cache.current_ast_cache().clear()
    yield
    _ast_cache.current_ast_cache().clear()


def _tree(source: str) -> ast.Module:
    return ast.parse(source)


def test_parse_cache_evicts_least_recently_used_to_stay_within_budget() -> None:
    cache = _AstParseCache(max_source_bytes=8)
    first = _tree("a = 1\n")
    second = _tree("b = 2\n")
    third = _tree("c = 3\n")
    cache.put("a" * 4, first)
    cache.put("b" * 4, second)

    assert cache.get("a" * 4) is first

    cache.put("c" * 4, third)
    stats = cache.stats()
    assert stats.source_bytes <= 8
    assert stats.entries == 2
    # ``b`` was the least recently used entry, so it made room for ``c``.
    assert cache.get("b" * 4) is None
    assert cache.get("a" * 4) is first
    assert cache.get("c" * 4) is third


def test_entry_larger_than_the_budget_is_served_but_never_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = _ast_cache.current_ast_cache()
    monkeypatch.setattr(cache, "max_source_bytes", 8)
    source = "def f():\n    return 1\n"

    tree = _ast_cache.parse_python_ast(source)

    assert isinstance(tree, ast.Module)
    stats = cache.stats()
    assert stats.entries == 0
    assert stats.source_bytes == 0


def test_inside_a_pass_the_cache_stops_admitting_once_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fixed corpus is swept repeatedly, so a fixed subset beats LRU churn."""
    runtime = RuntimeContext()
    runtime.cache_enabled = True
    first, second = "a = 1\n", "b = 2\n"

    with runtime_scope(runtime):
        cache = _ast_cache.current_ast_cache()
        monkeypatch.setattr(cache, "max_source_bytes", 8)
        _ast_cache.parse_python_ast(first)
        _ast_cache.parse_python_ast(second)
        stats = cache.stats()
        assert stats.entries == 1
        assert stats.source_bytes == len(first)
        assert _ast_cache.parse_python_ast(first) is not None
        assert cache.stats().hits == 1


def test_leaving_a_pass_drops_entries_admitted_inside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = RuntimeContext()
    inside, outside = "a = 1\n", "b = 2\n"

    with runtime_scope(runtime):
        cache = _ast_cache.current_ast_cache()
        monkeypatch.setattr(cache, "max_source_bytes", 32)
        enable_file_cache(runtime=runtime)
        _ast_cache.parse_python_ast(inside)
        assert cache.stats().entries == 1

    # Exiting the scope does not clear the scoped cache; a parse outside the
    # scope uses the process fallback cache instead.
    fallback = _ast_cache.current_ast_cache()
    assert fallback is not cache
    _ast_cache.parse_python_ast(outside)
    assert fallback.get(outside) is not None
    assert cache.stats().entries == 1

    with runtime_scope(runtime):
        # The pass boundary drops entries admitted inside it on the next
        # cache use, not as a side effect of inspecting stats.
        disable_file_cache(runtime=runtime)
        assert cache.stats().entries == 1
        assert cache.get(inside) is None
        _ast_cache.parse_python_ast(outside)
        assert cache.get(inside) is None
        assert cache.get(outside) is not None


def test_a_new_pass_drops_previous_entries_without_an_intervening_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enable/disable is the pass boundary even when no lookup observes it."""
    runtime = RuntimeContext()
    first, second = "x=1\n", "y=2\n"
    assert len(first) == len(second) == 4

    with runtime_scope(runtime):
        cache = _ast_cache.current_ast_cache()
        monkeypatch.setattr(cache, "max_source_bytes", 4)
        enable_file_cache(runtime=runtime)
        _ast_cache.parse_python_ast(first)
        # The pass budget is full, so a new source is refused admission.
        _ast_cache.parse_python_ast(second)
        disable_file_cache(runtime=runtime)
        # No parse-cache access between disable and the next enable.
        enable_file_cache(runtime=runtime)
        _ast_cache.parse_python_ast(second)
        assert cache.get(second) is not None
        assert cache.get(first) is None
        disable_file_cache(runtime=runtime)


def test_retained_source_bytes_stay_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = _ast_cache.current_ast_cache()
    monkeypatch.setattr(cache, "max_source_bytes", 32)
    for index in range(10):
        _ast_cache.parse_python_ast(f"value = {index}\n" * 2)

    stats = cache.stats()
    assert stats.entries > 0
    assert stats.source_bytes <= stats.max_source_bytes


def test_repeated_parses_of_the_same_source_hit_the_cache() -> None:
    source = "def f():\n    return 1\n"
    first = _ast_cache.parse_python_ast(source)
    second = _ast_cache.parse_python_ast(source)
    assert first is second
    stats = _ast_cache.current_ast_cache().stats()
    assert stats.misses == 1
    assert stats.hits == 1


def test_syntax_error_is_not_cached_and_reports_the_caller_filename() -> None:
    with pytest.raises(SyntaxError) as raised:
        _ast_cache.parse_python_ast("def broken(", filename="caller.py")
    assert raised.value.filename == "caller.py"
    assert _ast_cache.current_ast_cache().stats().entries == 0


def test_a_second_sweep_of_a_fixture_corpus_is_all_hits() -> None:
    """The working set fits the default budget: a repeat sweep re-parses nothing."""
    cache = _ast_cache.current_ast_cache()
    sources = [f"value_{index} = {index}\n" * 20 for index in range(50)]
    for source in sources:
        _ast_cache.parse_python_ast(source)
    before = cache.stats().hits
    for source in sources:
        _ast_cache.parse_python_ast(source)
    after = cache.stats().hits
    assert after - before == len(sources)


def test_interleaved_consumers_share_a_window_smaller_than_the_corpus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent detector sweeps reuse each other's parses inside the window.

    Even when the budget cannot hold the whole corpus, a second consumer
    arriving at the same file right after the first must hit.
    """
    cache = _ast_cache.current_ast_cache()
    sources = [f"value_{index} = {index}\n" for index in range(20)]
    monkeypatch.setattr(cache, "max_source_bytes", 32)
    for source in sources:
        _ast_cache.parse_python_ast(source)
        _ast_cache.parse_python_ast(source)
    stats = cache.stats()
    assert stats.hits == len(sources)
    assert stats.source_bytes <= stats.max_source_bytes


def test_concurrent_first_use_initializes_one_runtime_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent detector workers must share one cache, not orphan each other's."""
    runtime = RuntimeContext()
    real_init = _AstParseCache.__init__

    def slow_init(self, *args, **kwargs):
        time.sleep(0.05)
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(_AstParseCache, "__init__", slow_init)
    start = threading.Barrier(2)

    def fetch() -> _AstParseCache:
        start.wait(timeout=5)
        return _ast_cache.current_ast_cache(runtime=runtime)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _index: fetch(), range(2)))

    assert first is second
    assert runtime.python_ast_cache is first


def test_parse_cache_is_scoped_per_runtime() -> None:
    fallback_source = "f = 0\n"
    fallback = _ast_cache.current_ast_cache()
    fallback_tree = _ast_cache.parse_python_ast(fallback_source)
    fallback_before = fallback.stats()
    assert fallback_before.entries == 1

    outer = RuntimeContext(cache_enabled=True)
    inner = RuntimeContext(cache_enabled=False)
    first, second = "x = 1\n", "y = 2\n"

    with runtime_scope(outer):
        outer_cache = _ast_cache.current_ast_cache()
        assert outer_cache is not fallback
        outer_cache.max_source_bytes = len(first)
        outer_tree = _ast_cache.parse_python_ast(first)
        # Static admission: the full budget refuses the second source.
        _ast_cache.parse_python_ast(second)
        assert outer_cache.get(first) is outer_tree
        assert outer_cache.get(second) is None
        assert outer_cache.stats().entries == 1
        outer_before = outer_cache.stats()

        with runtime_scope(inner):
            inner_cache = _ast_cache.current_ast_cache()
            assert inner_cache is not outer_cache
            assert inner_cache is not fallback
            inner_cache.max_source_bytes = len(first)
            _ast_cache.parse_python_ast(first)
            # LRU admission: the second source evicts the first.
            _ast_cache.parse_python_ast(second)
            assert inner_cache.get(first) is None
            assert inner_cache.get(second) is not None
            inner_stats = inner_cache.stats()
            assert inner_stats.entries == 1
            assert inner_stats.hits == 1
            assert inner_stats.misses == 3

        # Exiting the inner scope neither clears nor flips the outer cache.
        assert outer_cache.stats() == outer_before
        assert _ast_cache.parse_python_ast(first) is outer_tree
        assert outer_cache.stats().hits == outer_before.hits + 1

    # Exiting the outer scope leaves the process fallback cache untouched.
    assert fallback.stats() == fallback_before
    assert _ast_cache.parse_python_ast(fallback_source) is fallback_tree
    assert fallback.stats().hits == fallback_before.hits + 1


def test_stats_is_read_only_from_a_foreign_context() -> None:
    runtime = RuntimeContext(cache_enabled=True)
    source = "def f():\n    return 1\n"

    with runtime_scope(runtime):
        cache = _ast_cache.current_ast_cache()
        tree = _ast_cache.parse_python_ast(source)
        before = cache.stats()
        assert before.entries == 1
        assert before.source_bytes == len(source)

    # Outside the runtime scope the ambient context is the process fallback
    # (cache disabled, pass generation 0); a foreign runtime scope is also
    # unrelated. Reading stats must not sync against either, clear entries,
    # or flip the admission policy.
    outside = cache.stats()
    assert outside == before
    assert outside.entries == before.entries
    assert outside.source_bytes == before.source_bytes

    with runtime_scope(RuntimeContext(cache_enabled=False)):
        foreign = cache.stats()
    assert foreign == before
    assert foreign.entries == before.entries
    assert foreign.source_bytes == before.source_bytes

    with runtime_scope(runtime):
        assert _ast_cache.parse_python_ast(source) is tree
        after = cache.stats()
        assert after.entries == before.entries
        assert after.source_bytes == before.source_bytes
        assert after.hits == before.hits + 1


def test_walk_nodes_matches_ast_walk() -> None:
    tree = ast.parse("x = 1\ny = [n for n in range(3)]\n")
    assert _ast_cache.walk_nodes(tree) == tuple(ast.walk(tree))


def test_walk_nodes_reuses_the_cached_tuple_for_roots_and_subtrees() -> None:
    tree = ast.parse("def f():\n    return [n for n in range(3)]\n")
    nodes = _ast_cache.walk_nodes(tree)
    assert nodes == tuple(ast.walk(tree))
    assert nodes[0] is tree
    assert _ast_cache.walk_nodes(tree) is nodes

    subtree = next(node for node in nodes if isinstance(node, ast.FunctionDef))
    subtree_nodes = _ast_cache.walk_nodes(subtree)
    assert subtree_nodes == tuple(ast.walk(subtree))
    assert _ast_cache.walk_nodes(subtree) is subtree_nodes


def test_walk_cache_never_pins_its_tree() -> None:
    tree = ast.parse("x = [n for n in range(3)]\n")
    _ast_cache.walk_nodes(tree)

    ref = weakref.ref(tree)
    del tree
    gc.collect()

    assert ref() is None
