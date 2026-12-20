"""Byte-budget eviction for the scan-scoped ``ParseTreeCache``.

The cache is a parse-sharing performance layer: eviction must only decide
what is re-parsed, never what a caller gets back. These tests pin the
budget accounting — least-recently-parsed first, source-byte cost floored
at one, phase-drain reconciliation — with a stand-in parser, so they need
no tree-sitter grammar.
"""

from __future__ import annotations

from amussis.base.runtime_state import make_runtime_context
from amussis.languages._framework.treesitter.imports.cache import ParseTreeCache

_GRAMMAR = "javascript"


class _FakeParser:
    """Stand-in parser returning a unique tree object per parse call."""

    def __init__(self) -> None:
        self.calls = 0

    def parse(self, source: bytes) -> dict:
        self.calls += 1
        return {"length": len(source)}


def _write(path, size: int) -> None:
    path.write_bytes(b"x" * size)


def _cache(root, *, max_bytes: int) -> tuple[ParseTreeCache, _FakeParser]:
    runtime = make_runtime_context()
    runtime.project_root = root
    cache = ParseTreeCache(runtime, max_bytes=max_bytes)
    cache.enable(root=root)
    return cache, _FakeParser()


def _cached_paths(cache: ParseTreeCache) -> set[str]:
    return {key[0] for key in cache._trees}


def test_lru_eviction_bounds_bytes_and_reparsing_is_identical(tmp_path):
    for name in ("a.js", "b.js", "c.js"):
        _write(tmp_path / name, 4)
    cache, parser = _cache(tmp_path, max_bytes=8)

    first_a = cache.get_or_parse("a.js", parser, _GRAMMAR)
    first_b = cache.get_or_parse("b.js", parser, _GRAMMAR)
    assert parser.calls == 2

    hit = cache.get_or_parse("a.js", parser, _GRAMMAR)
    assert hit is not None and hit[1] is first_a[1]
    assert parser.calls == 2, "a cache hit must not re-parse"

    cache.get_or_parse("c.js", parser, _GRAMMAR)
    assert parser.calls == 3

    # b, not the refreshed a, is evicted to fit the budget.
    paths = _cached_paths(cache)
    assert cache.resolve("a.js") in paths
    assert cache.resolve("c.js") in paths
    assert cache.resolve("b.js") not in paths
    assert cache._total_bytes == 8

    # An evicted file re-parses transparently: new tree object, same bytes.
    reparsed = cache.get_or_parse("b.js", parser, _GRAMMAR)
    assert reparsed is not None
    assert reparsed[0] == b"x" * 4
    assert reparsed[1] is not first_b[1]
    assert reparsed[1] == {"length": 4}


def test_entry_larger_than_the_budget_is_parsed_but_never_retained(tmp_path):
    _write(tmp_path / "big.js", 16)
    cache, parser = _cache(tmp_path, max_bytes=8)

    first = cache.get_or_parse("big.js", parser, _GRAMMAR)
    assert first is not None
    assert first[0] == b"x" * 16
    assert len(cache._trees) == 0
    assert cache._total_bytes == 0

    second = cache.get_or_parse("big.js", parser, _GRAMMAR)
    assert second is not None
    assert parser.calls == 2, "an unretained file must parse again"


def test_phase_drain_reconciles_a_lowered_budget(tmp_path):
    for name in ("a.js", "b.js"):
        _write(tmp_path / name, 4)
    cache, parser = _cache(tmp_path, max_bytes=8)
    cache.get_or_parse("a.js", parser, _GRAMMAR)
    cache.get_or_parse("b.js", parser, _GRAMMAR)
    assert len(cache._trees) == 2

    cache.max_bytes = 4
    cache.take_read_failures()

    assert len(cache._trees) == 1
    assert cache._total_bytes == 4
    # The most-recently-parsed entry survives the between-phases eviction.
    assert cache.resolve("b.js") in _cached_paths(cache)


def test_zero_length_file_counts_one_byte(tmp_path):
    _write(tmp_path / "empty_a.js", 0)
    _write(tmp_path / "empty_b.js", 0)
    cache, parser = _cache(tmp_path, max_bytes=1)

    cache.get_or_parse("empty_a.js", parser, _GRAMMAR)
    cache.get_or_parse("empty_b.js", parser, _GRAMMAR)

    assert len(cache._trees) == 1
    assert cache._total_bytes == 1


def test_restoring_the_same_entry_does_not_double_count_bytes(tmp_path):
    """A concurrent miss can parse and store one key twice."""
    _write(tmp_path / "a.js", 4)
    cache, parser = _cache(tmp_path, max_bytes=100)
    cache.get_or_parse("a.js", parser, _GRAMMAR)
    key = next(iter(cache._trees))
    source, tree = cache._trees[key]
    before = cache._total_bytes

    cache._store(key, source, tree)

    assert cache._total_bytes == before


def test_disable_releases_all_retained_bytes(tmp_path):
    _write(tmp_path / "a.js", 4)
    cache, parser = _cache(tmp_path, max_bytes=8)
    cache.get_or_parse("a.js", parser, _GRAMMAR)
    assert cache._total_bytes == 4

    cache.disable()

    assert cache._total_bytes == 0
    assert len(cache._trees) == 0
