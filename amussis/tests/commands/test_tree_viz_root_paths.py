"""``tree``/``viz`` paths are anchored at the project root, not the CWD.

Discovery keys are project-root relative (``pkg/a.py``).  The visualization
data layer re-anchored them with the CWD-based ``rel()``, so a run from outside
the project (``AMUSSIS_ROOT=<project>``) turned every key into a ``../``
detour: ``tree`` rendered the process CWD as a directory below ``src/`` and the
treemap embedded paths that resolve against the wrong tree.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import cli
from amussis.app.output.visualize_data import _collect_file_data


def _make_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    package = project / "pkg"
    package.mkdir(parents=True)
    (package / "a.py").write_text("print(1)\nprint(2)\n", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    return project, cwd


def _run_cli(
    monkeypatch,
    capsys,
    *,
    cwd: Path,
    project: Path,
    argv: list[str],
) -> tuple[int, str, str]:
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("AMUSSIS_ROOT", str(project))
    monkeypatch.setattr(sys, "argv", ["amussis", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    else:
        code = 0
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _embedded_tree(html: str) -> dict:
    marker = "const data = "
    start = html.index(marker) + len(marker)
    tree, _ = json.JSONDecoder().raw_decode(html[start:])
    return tree


def _tree_paths(node: dict) -> list[str]:
    paths = [node["path"]] if "path" in node else []
    for child in node.get("children", []):
        paths.extend(_tree_paths(child))
    return paths


def test_collect_file_data_emits_project_relative_paths(tmp_path, monkeypatch):
    project, cwd = _make_project(tmp_path)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("AMUSSIS_ROOT", str(project))
    lang = SimpleNamespace(file_finder=lambda _path: ["pkg/a.py"])

    rows = _collect_file_data(project, lang=lang)

    assert [row["path"] for row in rows] == ["pkg/a.py"]
    assert Path(rows[0]["abs_path"]) == (project / "pkg/a.py").resolve()


def test_tree_cli_renders_project_layout_from_outside_cwd(
    tmp_path, monkeypatch, capsys
):
    project, cwd = _make_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--depth", "3"],
    )

    assert code == 0, err
    assert "pkg/" in out
    assert "../" not in out


def test_tree_cli_relative_path_from_outside_cwd_is_not_duplicated(
    tmp_path, monkeypatch, capsys
):
    """A relative ``--path`` is project-root anchored, so its prefix must strip.

    Discovery resolves ``pkg`` against ``AMUSSIS_ROOT``, not the CWD; a prefix
    computed from the CWD never matches and the scan directory renders twice.
    """
    project, cwd = _make_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "pkg", "--depth", "2"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("pkg/")
    assert sum(1 for line in lines if line.strip().startswith("pkg/")) == 1
    assert "a.py" in out


def test_tree_cli_dot_path_from_outside_cwd_roots_at_the_project(
    tmp_path, monkeypatch, capsys
):
    """``--path .`` means the project root, so the root is named for the project."""
    project, cwd = _make_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", ".", "--depth", "2"],
    )

    assert code == 0, err
    assert out.splitlines()[0].startswith(f"{project.name}/")


def test_viz_cli_embeds_project_relative_paths(tmp_path, monkeypatch, capsys):
    project, cwd = _make_project(tmp_path)
    output = tmp_path / "treemap.html"

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["viz", "--output", str(output)],
    )

    assert code == 0, err
    tree = _embedded_tree(output.read_text(encoding="utf-8"))
    assert _tree_paths(tree) == ["pkg/a.py"]


def _make_lib_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    package = project / "lib" / "pkg"
    package.mkdir(parents=True)
    (package / "a.py").write_text("x = 1\n", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    return project, cwd


@pytest.mark.parametrize("focus", ["pkg", "lib/pkg"])
def test_tree_focus_is_relative_to_the_scanned_directory(
    tmp_path, monkeypatch, capsys, focus
):
    """``--focus`` names a path below ``--path``, not below the project root.

    The tree keeps its discovery keys project-root-relative, so scanning
    ``lib/`` rendered ``lib/pkg`` while the documented focus spelling is
    ``pkg``. The project-relative prefix of the scan target must be cut before
    matching, or a library-root layout refuses a focus that exists.
    """
    project, cwd = _make_lib_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "lib", "--focus", focus, "--depth", "3"],
    )

    assert code == 0, err
    assert "pkg/" in out
    assert "a.py" in out


def _make_lib_with_src_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    (project / "lib" / "src").mkdir(parents=True)
    (project / "lib" / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (project / "lib" / "pkg").mkdir()
    (project / "lib" / "pkg" / "b.py").write_text("y = 2\n", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    return project, cwd


def test_tree_focus_finds_a_literal_src_subtree_under_a_non_root_scan(
    tmp_path, monkeypatch, capsys
):
    """A non-root scan target's own ``src/`` child is not the virtual root."""
    project, cwd = _make_lib_with_src_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "lib", "--focus", "src", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("src/")
    assert "a.py" in out
    assert "b.py" not in out
    assert "pkg/" not in out


def test_tree_focus_finds_a_file_inside_a_literal_src_dir(tmp_path, monkeypatch, capsys):
    """``--focus src/a.py`` resolves the literal ``src`` child's file."""
    project, cwd = _make_lib_with_src_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "lib", "--focus", "src/a.py", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0].startswith("a.py")
    assert "b.py" not in out
    assert "pkg/" not in out


def test_tree_focus_still_accepts_a_virtual_src_prefix_on_a_root_scan(
    tmp_path, monkeypatch, capsys
):
    """A root scan strips ``src/`` from keys, so ``--focus src/pkg`` still resolves."""
    project, cwd = _make_src_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--focus", "src/pkg", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("pkg/")
    assert "a.py" in out
    assert "b.py" not in out
    assert "test_a.py" not in out


def test_tree_focus_bare_src_on_a_root_scan_is_refused(tmp_path, monkeypatch, capsys):
    """Bare ``--focus src`` names no real subtree: the virtual root is not one."""
    project, cwd = _make_src_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--focus", "src", "--depth", "3"],
    )

    assert code == 2
    assert "Directory not found: src" in err
    assert out == ""


def test_tree_focus_below_a_src_scan_target_keeps_the_src_prefix(
    tmp_path, monkeypatch, capsys
):
    """``--path src/pkg --focus pkg`` names a missing child, not the scan root."""
    project, cwd = _make_src_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "src/pkg", "--focus", "pkg", "--depth", "3"],
    )

    assert code == 2
    assert "Directory not found: pkg" in err
    assert out == ""


def test_tree_focus_on_the_scan_target_itself_keeps_the_root(
    tmp_path, monkeypatch, capsys
):
    """``--path src/pkg --focus src/pkg`` renders the scan root once as ``pkg/``."""
    project, cwd = _make_src_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "src/pkg", "--focus", "src/pkg", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("pkg/")
    assert "src/" not in out
    assert "a.py" in out
    assert "b.py" not in out
    assert "test_a.py" not in out


def test_tree_focus_accepts_the_scan_target_path_on_a_non_src_scan(
    tmp_path, monkeypatch, capsys
):
    """``--path lib/pkg --focus lib/pkg`` resolves to the rendered scan root."""
    project, cwd = _make_lib_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "lib/pkg", "--focus", "lib/pkg", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("pkg/")
    assert "lib/" not in out
    assert "a.py" in out


def _make_lib_layout_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    (project / "lib" / "pkg").mkdir(parents=True)
    (project / "lib" / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (project / "tests").mkdir()
    (project / "tests" / "test_a.py").write_text("y = 2\n", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    return project, cwd


def test_tree_root_is_the_scan_path_basename_not_src(tmp_path, monkeypatch, capsys):
    """A lib/+tests/ project renders under its own root, not under src/."""
    project, cwd = _make_lib_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("project/")
    assert "  lib/" in out
    assert "  tests/" in out
    assert "src/" not in out


def _make_src_layout_project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    (project / "src" / "pkg").mkdir(parents=True)
    (project / "src" / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (project / "srcpkg").mkdir()
    (project / "srcpkg" / "b.py").write_text("y = 2\n", encoding="utf-8")
    (project / "tests").mkdir()
    (project / "tests" / "test_a.py").write_text("z = 3\n", encoding="utf-8")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    return project, cwd


def test_tree_strips_only_a_real_leading_src_segment(tmp_path, monkeypatch, capsys):
    """src/ is the virtual source root; srcpkg/ is an ordinary directory."""
    project, cwd = _make_src_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("project/")
    assert "  pkg/" in out
    assert "  tests/" in out
    assert "  srcpkg/" in out
    assert "  src/" not in out


def test_tree_focus_bare_src_on_a_src_scan_target_keeps_the_root(
    tmp_path, monkeypatch, capsys
):
    """Scanning ``src`` names that target, so ``--focus src`` keeps the scan root."""
    project, cwd = _make_src_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "src", "--focus", "src", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("src/")
    assert "  pkg/" in out
    assert "a.py" in out
    assert "srcpkg/" not in out
    assert "test_a.py" not in out


def test_tree_focus_on_a_src_scan_target_resolves_scan_relative_paths(
    tmp_path, monkeypatch, capsys
):
    """A ``--path src`` scan exposes ``pkg`` without repeating ``src/``."""
    project, cwd = _make_src_layout_project(tmp_path)

    code, out, err = _run_cli(
        monkeypatch,
        capsys,
        cwd=cwd,
        project=project,
        argv=["tree", "--path", "src", "--focus", "src/pkg", "--depth", "3"],
    )

    assert code == 0, err
    lines = [line for line in out.splitlines() if line.strip()]
    assert lines[0].startswith("pkg/")
    assert "src/" not in out
    assert "a.py" in out
    assert "b.py" not in out
    assert "test_a.py" not in out
