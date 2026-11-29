"""Direct coverage for flat-directory stats helpers."""

from __future__ import annotations

from pathlib import Path

import amussis.engine.detectors._flat_dirs.stats as stats_mod


def test_build_dir_stats_counts_parent_dirs_and_children(tmp_path: Path) -> None:
    scan_root = tmp_path
    pkg = scan_root / "pkg"
    sub = pkg / "sub"
    pkg.mkdir()
    sub.mkdir()
    (pkg / "alpha.py").write_text("alpha\n")
    (sub / "beta.py").write_text("beta\n")

    dir_counts, child_dirs = stats_mod.build_dir_stats(
        scan_root,
        ["pkg/alpha.py", "pkg/sub/beta.py"],
    )

    pkg_key = str(pkg.resolve())
    sub_key = str(sub.resolve())

    assert dir_counts[pkg_key] == 1
    assert dir_counts[sub_key] == 1
    assert child_dirs[pkg_key] == {sub_key}


def test_build_dir_stats_skips_unresolvable_paths(monkeypatch, tmp_path: Path) -> None:
    scan_root = tmp_path
    good = scan_root / "good.py"
    good.write_text("ok\n")

    def _fake_resolve_scan_file(file_path: str, *, scan_root: Path) -> Path:
        if file_path == "bad.py":
            raise OSError("boom")
        return scan_root / file_path

    monkeypatch.setattr(stats_mod, "resolve_scan_file", _fake_resolve_scan_file)

    dir_counts, child_dirs = stats_mod.build_dir_stats(scan_root, ["bad.py", "good.py"])

    assert dir_counts[str(scan_root.resolve())] == 1
    assert child_dirs == {}


def test_symlink_pointing_outside_root_falls_back_to_lexical_parent(
    tmp_path: Path,
) -> None:
    """A symlink whose target escapes the scan root still counts in its directory.

    ``.resolve()`` followed the link and ``relative_to(scan_root)`` raised, so
    the file was dropped from the census: its directory could slip under the
    flat-directory threshold and never be reported.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "target.py").write_text("x = 1\n")
    scan_root = tmp_path / "scan"
    pkg = scan_root / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "linked.py").symlink_to(outside / "target.py")

    dir_counts, _ = stats_mod.build_dir_stats(scan_root, ["pkg/linked.py"])

    assert dir_counts[str(pkg.resolve())] == 1

def test_symlink_directory_pointing_outside_root_keeps_keys_inside_root(
    tmp_path: Path,
) -> None:
    """A file reached through an escaping directory link is filed inside the root."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.py").write_text("x = 1\n")
    scan_root = tmp_path / "scan"
    scan_root.mkdir()
    (scan_root / "linked").symlink_to(outside)

    dir_counts, _ = stats_mod.build_dir_stats(scan_root, ["linked/x.py"])

    assert dir_counts == {str(scan_root / "linked"): 1}

def test_all_tracked_dirs_unions_counts_and_child_relationships() -> None:
    tracked = stats_mod.all_tracked_dirs(
        {"a": 1},
        {"b": {"c"}, "d": {"e", "f"}},
    )

    assert tracked == {"a", "b", "c", "d", "e", "f"}
