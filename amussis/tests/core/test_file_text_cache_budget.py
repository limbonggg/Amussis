"""Byte-budget eviction for ``FileTextCache``.

The cache is a read-through performance layer: eviction must only decide
what is re-read from disk, never what a caller gets back. These tests pin
the budget accounting — least-recently-read first, on-disk byte cost, a
floor of one byte per entry — with small synthetic files, plus the
guardrail that evicted and never-retained entries still read correctly.
"""

from __future__ import annotations

import amussis.base.runtime_state as runtime_state


def _write(path, size: int) -> str:
    path.write_bytes(b"x" * size)
    return str(path)


def test_lru_eviction_bounds_bytes_and_rereads_stay_correct(tmp_path):
    a = _write(tmp_path / "a.txt", 4)
    b = _write(tmp_path / "b.txt", 4)
    c = _write(tmp_path / "c.txt", 4)
    cache = runtime_state.FileTextCache(max_bytes=8)
    cache.enable()

    assert cache.read_result(a).content == "xxxx"
    assert cache.read_result(b).content == "xxxx"
    cache.read_result(a)  # cache hit: a becomes the most-recently-read entry
    assert cache.read_result(c).content == "xxxx"

    # b, not the refreshed a, is evicted to fit the budget.
    assert set(cache._values) == {a, c}
    assert cache._total_bytes == 8

    # An evicted entry is re-read transparently with an identical result.
    reread = cache.read_result(b)
    assert reread.ok is True
    assert reread.content == "xxxx"


def test_entry_larger_than_the_budget_is_served_but_never_retained(tmp_path):
    big = _write(tmp_path / "big.txt", 16)
    cache = runtime_state.FileTextCache(max_bytes=8)
    cache.enable()

    first = cache.read_result(big)
    assert first.ok is True
    assert len(first.content) == 16
    assert len(cache._values) == 0
    assert cache._total_bytes == 0

    second = cache.read_result(big)
    assert second.ok is True
    assert len(second.content) == 16
    assert len(cache._values) == 0


def test_error_entries_count_one_byte_and_stay_bounded(tmp_path):
    cache = runtime_state.FileTextCache(max_bytes=3)
    cache.enable()
    missing = [str(tmp_path / f"gone{i}.py") for i in range(5)]
    for path in missing:
        result = cache.read_result(path)
        assert result.error_kind == "FileNotFoundError"

    assert len(cache._values) == 3
    assert cache._total_bytes == 3
    # Eviction never changes what a repeated read reports.
    assert cache.read_result(missing[0]).error_kind == "FileNotFoundError"


def test_zero_length_file_counts_one_byte(tmp_path):
    empty_a = _write(tmp_path / "empty_a.txt", 0)
    empty_b = _write(tmp_path / "empty_b.txt", 0)
    cache = runtime_state.FileTextCache(max_bytes=1)
    cache.enable()

    cache.read_result(empty_a)
    cache.read_result(empty_b)

    assert len(cache._values) == 1
    assert cache._total_bytes == 1


def test_constructor_override_sets_the_budget():
    assert runtime_state.FileTextCache(max_bytes=123).max_bytes == 123
    assert runtime_state.FileTextCache().max_bytes > 123


def test_disable_releases_all_retained_bytes(tmp_path):
    cache = runtime_state.FileTextCache(max_bytes=64)
    cache.enable()
    cache.read_result(_write(tmp_path / "x.txt", 8))
    assert cache._total_bytes == 8

    cache.disable()

    assert cache._total_bytes == 0
    assert len(cache._values) == 0
