"""Scan-scoped path memo: same-pass hits, pass-boundary clearing, root keys.

The memo lives on ``RuntimeContext`` and follows the file-text cache's
enable/disable pair, which is the scan pass boundary. These tests prove a
second lookup inside one pass does no path resolution, that nothing survives
the pass, and that a changed project root is never served from an entry made
under the old one.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import amussis.base.discovery.path_resolution as path_resolution
from amussis.base.discovery.file_paths import (
    rel,
    rel_to_project,
    resolve_path,
    resolve_scan_file,
)
from amussis.base.runtime_state import PathMemo, RuntimeContext, runtime_scope


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    return root


def _symlink_dir(link: Path, target: Path) -> None:
    """Create a directory symlink, or skip where the host forbids it."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:  # Windows privilege, odd FS
        pytest.skip(f"directory symlinks unavailable: {exc}")


def test_second_lookup_in_the_same_pass_resolves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    runtime = RuntimeContext(project_root=root)
    calls: list[Path] = []
    real_resolve = Path.resolve

    def counting_resolve(self: Path, *args, **kwargs) -> Path:
        calls.append(self)
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counting_resolve)
    monkeypatch.chdir(root)

    def lookups() -> tuple[str, str, str, Path]:
        return (
            rel("pkg/mod.py"),
            rel_to_project("pkg/mod.py"),
            resolve_path("pkg/mod.py"),
            resolve_scan_file("pkg/mod.py", scan_root=root),
        )

    with runtime_scope(runtime):
        runtime.file_text_cache.enable()
        first = lookups()
        after_first = len(calls)
        second = lookups()

    assert first == second
    assert first[0] == first[1] == "pkg/mod.py"
    assert after_first > 0
    assert len(calls) == after_first, "the second lookup must be a memo hit"


def test_pass_boundary_drops_every_entry(tmp_path: Path) -> None:
    root = _project(tmp_path)
    runtime = RuntimeContext(project_root=root)

    with runtime_scope(runtime):
        runtime.file_text_cache.enable()
        rel_to_project("pkg/mod.py")
        resolve_scan_file("pkg/mod.py", scan_root=root)
        assert len(runtime.path_memo) > 0

        runtime.file_text_cache.disable()
        assert len(runtime.path_memo) == 0


@pytest.mark.skipif(
    os.name == "nt",
    reason="creating directory symlinks needs a privilege Windows CI does not grant",
)
def test_a_new_pass_does_not_read_the_previous_pass(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "other").mkdir()
    (root / "other" / "mod.py").write_text("y = 2\n", encoding="utf-8")
    link = root / "link"
    _symlink_dir(link, root / "pkg")
    runtime = RuntimeContext(project_root=root)

    with runtime_scope(runtime):
        runtime.file_text_cache.enable()
        assert resolve_scan_file("link/mod.py", scan_root=root) == (
            root / "pkg" / "mod.py"
        ).resolve()
        runtime.file_text_cache.disable()

        # Repoint the symlink: a surviving entry would still answer with the
        # old target. The next pass must re-resolve instead.
        link.unlink()
        _symlink_dir(link, root / "other")
        runtime.file_text_cache.enable()
        assert resolve_scan_file("link/mod.py", scan_root=root) == (
            root / "other" / "mod.py"
        ).resolve()


def test_changing_the_root_mid_pass_is_not_served_from_the_memo(tmp_path: Path) -> None:
    root = _project(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    runtime = RuntimeContext(project_root=root)

    with runtime_scope(runtime):
        runtime.path_memo.enable()
        assert rel_to_project(str(root / "pkg" / "mod.py")) == "pkg/mod.py"
        runtime.project_root = other
        # Same absolute input, different root: the answer must change even
        # though the path spelling is identical.
        assert rel_to_project(str(root / "pkg" / "mod.py")) == "../project/pkg/mod.py"


def test_memo_is_bounded(tmp_path: Path) -> None:
    memo = PathMemo(max_entries=2)
    memo.enable()
    memo.put(("a",), "a")
    memo.put(("b",), "b")
    memo.put(("c",), "c")

    assert len(memo) == 2
    assert memo.get(("a",)) is None
    assert memo.get(("b",)) == "b"
    assert memo.get(("c",)) == "c"


def test_memo_is_inert_while_disabled() -> None:
    memo = PathMemo()
    memo.put(("a",), "a")
    assert memo.get(("a",)) is None
    assert len(memo) == 0


@pytest.mark.parametrize("max_entries", [0, -1])
def test_memo_with_nonpositive_capacity_never_stores(max_entries: int) -> None:
    memo = PathMemo(max_entries=max_entries)
    memo.enable()

    memo.put(("a",), "a")

    assert memo.get(("a",)) is None
    assert len(memo) == 0


def test_memoized_resolution_survives_a_removed_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    runtime = RuntimeContext(project_root=root)

    def removed_cwd() -> str:
        raise FileNotFoundError(2, "No such file or directory")

    # Patch the module seam rather than ``os.getcwd``: Windows 3.11
    # ``Path.resolve`` queries the OS CWD even for absolute paths, which is
    # outside the invariant under test. An absolute runtime root must never
    # consult this seam, so a CWD it cannot report survives resolution.
    monkeypatch.setattr(path_resolution, "_cwd", removed_cwd)
    with runtime_scope(runtime):
        runtime.path_memo.enable()
        assert rel_to_project("pkg/mod.py") == "pkg/mod.py"
        assert resolve_path("pkg/mod.py") == str((root / "pkg" / "mod.py").resolve())
        assert len(runtime.path_memo) > 0


def test_absolute_runtime_root_helpers_never_query_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    runtime = RuntimeContext(project_root=root)
    target = (root / "pkg" / "mod.py").resolve()
    calls: list[str] = []

    def counting_cwd() -> str:
        calls.append("cwd")
        return os.getcwd()

    # Count the module seam; ``Path.resolve`` itself queries the OS CWD on
    # Windows 3.11, so patching ``os.getcwd`` would count the wrong layer.
    monkeypatch.setattr(path_resolution, "_cwd", counting_cwd)
    with runtime_scope(runtime):
        runtime.path_memo.enable()
        assert rel_to_project("pkg/mod.py") == "pkg/mod.py"
        assert resolve_path("pkg/mod.py") == str(target)
        assert resolve_scan_file("pkg/mod.py", scan_root=root) == target

    assert calls == [], "absolute roots must not query CWD on memoized helpers"


def test_relative_rel_invalidates_on_mid_pass_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path)
    (root / "other").mkdir()
    runtime = RuntimeContext(project_root=root)

    with runtime_scope(runtime):
        runtime.path_memo.enable()
        monkeypatch.chdir(root / "pkg")
        assert rel("mod.py") == "pkg/mod.py"
        monkeypatch.chdir(root / "other")
        assert rel("mod.py") == "other/mod.py"


def test_relative_project_root_invalidates_on_mid_pass_chdir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    (first / "project" / "pkg").mkdir(parents=True)
    (second / "project" / "pkg").mkdir(parents=True)
    runtime = RuntimeContext()

    with runtime_scope(runtime):
        runtime.path_memo.enable()
        monkeypatch.chdir(first)
        assert resolve_path("pkg/mod.py", project_root="project") == str(
            (first / "project" / "pkg" / "mod.py").resolve()
        )
        monkeypatch.chdir(second)
        assert resolve_path("pkg/mod.py", project_root="project") == str(
            (second / "project" / "pkg" / "mod.py").resolve()
        )
