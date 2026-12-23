"""Byte-budgeted parse cache and non-pinning walk cache for Python ASTs.

The parse cache is keyed on source content, so its cost is tree memory (about
35x source bytes), not entry count: the budget is enforced in source bytes and
eviction only decides what gets re-parsed. The walk cache is keyed on tree
identity; it stores descendants only so it can never keep an evicted tree
alive.
"""

from __future__ import annotations

import ast
import gc
import weakref

import pytest

from amussis.base.discovery.source import disable_file_cache, enable_file_cache
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python import _ast_cache
from amussis.languages.python._ast_cache import _AstParseCache


@pytest.fixture(autouse=True)
def _fresh_caches():
    _ast_cache._PARSE_CACHE.clear()
    _ast_cache._WALK_CACHE.clear()
    yield
    _ast_cache._PARSE_CACHE.clear()
    _ast_cache._WALK_CACHE.clear()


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
    monkeypatch.setattr(_ast_cache._PARSE_CACHE, "max_source_bytes", 8)
    source = "def f():\n    return 1\n"

    tree = _ast_cache.parse_python_ast(source)

    assert isinstance(tree, ast.Module)
    stats = _ast_cache._PARSE_CACHE.stats()
    assert stats.entries == 0
    assert stats.source_bytes == 0


def test_inside_a_pass_the_cache_stops_admitting_once_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fixed corpus is swept repeatedly, so a fixed subset beats LRU churn."""
    monkeypatch.setattr(_ast_cache._PARSE_CACHE, "max_source_bytes", 8)
    runtime = RuntimeContext()
    runtime.cache_enabled = True
    first, second = "a = 1\n", "b = 2\n"

    with runtime_scope(runtime):
        _ast_cache.parse_python_ast(first)
        _ast_cache.parse_python_ast(second)
        stats = _ast_cache._PARSE_CACHE.stats()
        assert stats.entries == 1
        assert stats.source_bytes == len(first)
        assert _ast_cache.parse_python_ast(first) is not None
        assert _ast_cache._PARSE_CACHE.stats().hits == 1


def test_leaving_a_pass_drops_entries_admitted_inside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_ast_cache._PARSE_CACHE, "max_source_bytes", 32)
    runtime = RuntimeContext()
    runtime.cache_enabled = True
    inside, outside = "a = 1\n", "b = 2\n"

    with runtime_scope(runtime):
        _ast_cache.parse_python_ast(inside)
    # Leaving the pass drops what was admitted inside it on the next cache
    # use, not as a side effect of inspecting stats.
    _ast_cache.parse_python_ast(outside)
    stats = _ast_cache._PARSE_CACHE.stats()
    assert stats.entries == 1
    assert _ast_cache._PARSE_CACHE.get(inside) is None
    assert _ast_cache._PARSE_CACHE.get(outside) is not None


def test_a_new_pass_drops_previous_entries_without_an_intervening_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enable/disable is the pass boundary even when no lookup observes it."""
    monkeypatch.setattr(_ast_cache._PARSE_CACHE, "max_source_bytes", 4)
    runtime = RuntimeContext()
    first, second = "x=1\n", "y=2\n"
    assert len(first) == len(second) == 4

    with runtime_scope(runtime):
        enable_file_cache(runtime=runtime)
        _ast_cache.parse_python_ast(first)
        # The pass budget is full, so a new source is refused admission.
        _ast_cache.parse_python_ast(second)
        disable_file_cache(runtime=runtime)
        # No parse-cache access between disable and the next enable.
        enable_file_cache(runtime=runtime)
        _ast_cache.parse_python_ast(second)
        assert _ast_cache._PARSE_CACHE.get(second) is not None
        assert _ast_cache._PARSE_CACHE.get(first) is None
        disable_file_cache(runtime=runtime)


def test_retained_source_bytes_stay_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_ast_cache._PARSE_CACHE, "max_source_bytes", 32)
    for index in range(10):
        _ast_cache.parse_python_ast(f"value = {index}\n" * 2)

    stats = _ast_cache._PARSE_CACHE.stats()
    assert stats.entries > 0
    assert stats.source_bytes <= stats.max_source_bytes


def test_repeated_parses_of_the_same_source_hit_the_cache() -> None:
    source = "def f():\n    return 1\n"
    first = _ast_cache.parse_python_ast(source)
    second = _ast_cache.parse_python_ast(source)
    assert first is second
    stats = _ast_cache._PARSE_CACHE.stats()
    assert stats.misses == 1
    assert stats.hits == 1


def test_syntax_error_is_not_cached_and_reports_the_caller_filename() -> None:
    with pytest.raises(SyntaxError) as raised:
        _ast_cache.parse_python_ast("def broken(", filename="caller.py")
    assert raised.value.filename == "caller.py"
    assert _ast_cache._PARSE_CACHE.stats().entries == 0


def test_a_second_sweep_of_a_fixture_corpus_is_all_hits() -> None:
    """The working set fits the default budget: a repeat sweep re-parses nothing."""
    sources = [f"value_{index} = {index}\n" * 20 for index in range(50)]
    for source in sources:
        _ast_cache.parse_python_ast(source)
    before = _ast_cache._PARSE_CACHE.stats().hits
    for source in sources:
        _ast_cache.parse_python_ast(source)
    after = _ast_cache._PARSE_CACHE.stats().hits
    assert after - before == len(sources)


def test_interleaved_consumers_share_a_window_smaller_than_the_corpus(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent detector sweeps reuse each other's parses inside the window.

    Even when the budget cannot hold the whole corpus, a second consumer
    arriving at the same file right after the first must hit.
    """
    sources = [f"value_{index} = {index}\n" for index in range(20)]
    monkeypatch.setattr(_ast_cache._PARSE_CACHE, "max_source_bytes", 32)
    for source in sources:
        _ast_cache.parse_python_ast(source)
        _ast_cache.parse_python_ast(source)
    stats = _ast_cache._PARSE_CACHE.stats()
    assert stats.hits == len(sources)
    assert stats.source_bytes <= stats.max_source_bytes


def test_walk_nodes_matches_ast_walk() -> None:
    tree = ast.parse("x = 1\ny = [n for n in range(3)]\n")
    assert _ast_cache.walk_nodes(tree) == tuple(ast.walk(tree))


def test_walk_cache_never_pins_its_tree() -> None:
    tree = ast.parse("x = [n for n in range(3)]\n")
    _ast_cache.walk_nodes(tree)
    assert len(_ast_cache._WALK_CACHE) == 1

    ref = weakref.ref(tree)
    del tree
    gc.collect()

    assert ref() is None
    assert len(_ast_cache._WALK_CACHE) == 0


def test_walk_cache_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_ast_cache, "_WALK_CACHE_MAX_ENTRIES", 2)
    trees = [ast.parse(f"x = {index}\n") for index in range(4)]
    for tree in trees:
        _ast_cache.walk_nodes(tree)
    assert len(_ast_cache._WALK_CACHE) <= 2


def test_walk_cache_evicts_the_oldest_entry_at_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_ast_cache, "_WALK_CACHE_MAX_ENTRIES", 2)
    trees = [ast.parse(f"x = {index}\n") for index in range(3)]
    for tree in trees:
        _ast_cache.walk_nodes(tree)

    assert len(_ast_cache._WALK_CACHE) == 2
    assert trees[0] not in _ast_cache._WALK_CACHE
    assert trees[1] in _ast_cache._WALK_CACHE
    assert trees[2] in _ast_cache._WALK_CACHE
