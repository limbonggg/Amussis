"""Regression tests: the source-file cache must never outlive a scan pass.

The product promise is that a scan reflects the tree on disk. A long-lived or
embedded process (review runner, test harness, server wrapping the CLI) that
scans, changes the tree, and rescans must see the change -- so file lists
cached by a finished pass may not be served to the next one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import amussis.base.discovery.source as source_mod
from amussis.base.discovery.source import (
    SourceDiscoveryOptions,
    clear_source_file_cache_for_tests,
    disable_file_cache,
    enable_file_cache,
    file_cache_scope,
    find_py_files,
    find_source_files,
    is_file_cache_enabled,
)
from amussis.base.runtime_state import (
    current_runtime_context,
    make_runtime_context,
    runtime_scope,
)


@pytest.fixture()
def project(tmp_path: Path):
    """A one-package project rooted at tmp_path, with an isolated runtime."""
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")

    runtime = make_runtime_context()
    runtime.project_root = root
    with runtime_scope(runtime):
        clear_source_file_cache_for_tests()
        yield root
        clear_source_file_cache_for_tests()


def test_new_file_is_visible_to_the_next_pass(project: Path) -> None:
    """A file added between two scan passes must appear in the second pass."""
    src = project / "src"
    with file_cache_scope():
        assert find_py_files(src) == ["src/a.py"]
        # Premise: the first pass really did cache the discovery result.
        assert current_runtime_context().source_file_cache.values

    (src / "b.py").write_text("y = 2\n")

    # A second pass is a second scan: it must see the tree as it is now.
    with file_cache_scope():
        assert find_py_files(src) == ["src/a.py", "src/b.py"]


def test_deleted_file_disappears_from_the_next_pass(project: Path) -> None:
    """A file removed between two scan passes must vanish from the second."""
    src = project / "src"
    (src / "b.py").write_text("y = 2\n")
    with file_cache_scope():
        assert find_py_files(src) == ["src/a.py", "src/b.py"]
        # Premise: the first pass really did cache the discovery result.
        assert current_runtime_context().source_file_cache.values

    (src / "a.py").unlink()

    with file_cache_scope():
        assert find_py_files(src) == ["src/b.py"]


def test_discovery_outside_a_pass_never_serves_a_stale_list(project: Path) -> None:
    """An unscoped call re-walks, so an embedded rescan cannot be stale.

    ``find_py_files`` is called directly here with no ``file_cache_scope``: a
    harness that scans, mutates, and rescans without opening a pass still sees
    the current tree.
    """
    src = project / "src"
    assert find_py_files(src) == ["src/a.py"]

    (src / "b.py").write_text("y = 2\n")
    assert find_py_files(src) == ["src/a.py", "src/b.py"]


def test_two_scan_roots_do_not_share_cache_entries(project: Path) -> None:
    """Different roots under one project must not collide in the cache."""
    left = project / "left"
    right = project / "right"
    left.mkdir()
    right.mkdir()
    (left / "only_left.py").write_text("")
    (right / "only_right.py").write_text("")

    with file_cache_scope():
        assert find_py_files(left) == ["left/only_left.py"]
        assert find_py_files(right) == ["right/only_right.py"]
        # Re-reading the first root must still answer from its own entry.
        assert find_py_files(left) == ["left/only_left.py"]
        assert find_py_files(right) == ["right/only_right.py"]


def test_repeated_calls_inside_one_pass_walk_the_tree_once(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cache keeps its benefit: one walk per (root, extensions, filters)."""
    src = project / "src"
    real_walk = source_mod.os.walk
    walked: list[str] = []

    def counting_walk(top, *args, **kwargs):
        walked.append(str(top))
        return real_walk(top, *args, **kwargs)

    monkeypatch.setattr(source_mod.os, "walk", counting_walk)

    with file_cache_scope():
        first = find_py_files(src)
        second = find_py_files(src)
        third = find_py_files(src)

    assert first == second == third == ["src/a.py"]
    assert walked.count(str(src)) == 1


def test_leaked_enabled_flag_still_starts_a_clean_pass(project: Path) -> None:
    """A pass that opened but never closed must not poison the next one.

    ``run_scan_generation`` calls ``enable_file_cache()`` and then
    ``enable_parse_cache()`` *before* its ``try`` block. If the latter raises,
    ``disable_file_cache()`` never runs and the flag stays raised. The next
    scan's enable must still invalidate, or it serves the previous file list.
    """
    src = project / "src"
    enable_file_cache()
    assert is_file_cache_enabled()
    assert find_py_files(src) == ["src/a.py"]
    assert current_runtime_context().source_file_cache.values

    # The leaked state: no disable happened, and the tree changed.
    (src / "b.py").write_text("y = 2\n")

    enable_file_cache()  # next scan opens its pass on the still-raised flag
    try:
        assert find_py_files(src) == ["src/a.py", "src/b.py"]
    finally:
        disable_file_cache()


def test_nested_pass_does_not_discard_the_outer_pass(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nesting keeps the perf contract: the outer pass walks the tree once."""
    src = project / "src"
    real_walk = source_mod.os.walk
    walked: list[str] = []

    def counting_walk(top, *args, **kwargs):
        walked.append(str(top))
        return real_walk(top, *args, **kwargs)

    monkeypatch.setattr(source_mod.os, "walk", counting_walk)

    with file_cache_scope():
        assert find_py_files(src) == ["src/a.py"]
        with file_cache_scope():
            assert find_py_files(src) == ["src/a.py"]
        assert find_py_files(src) == ["src/a.py"]

    assert walked.count(str(src)) == 1


def test_injected_cache_is_consulted_and_caller_owned(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicitly injected cache is consulted; its owner controls invalidation.

    The ambient pass gate does not apply here: a caller that hands in a cache
    has taken responsibility for the snapshot it serves. The assertion is that
    the injected cache is actually read (one walk for two identical calls) and
    that clearing it refreshes the result -- not that stale output is correct.
    """
    src = project / "src"
    runtime = make_runtime_context()
    runtime.project_root = project
    cache = runtime.source_file_cache
    real_walk = source_mod.os.walk
    walks: list[str] = []

    def counting_walk(top, *args, **kwargs):
        walks.append(str(top))
        return real_walk(top, *args, **kwargs)

    monkeypatch.setattr(source_mod.os, "walk", counting_walk)

    with runtime_scope(runtime):
        options = SourceDiscoveryOptions(source_file_cache=cache)
        first = find_source_files(src, [".py"], options)
        second = find_source_files(src, [".py"], options)
        cache.clear()
        third = find_source_files(src, [".py"], options)

    assert first == second == ["src/a.py"]
    # Two identical calls, one walk: the injected cache was read, not ignored.
    assert walks.count(str(src)) == 2
    assert third == ["src/a.py"]
