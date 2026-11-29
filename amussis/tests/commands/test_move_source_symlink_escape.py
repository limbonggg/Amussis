"""F5: a directory move whose source holds an escaping symlink.

``move <dir> <dest>`` collects every file under the source and *resolves* it,
then :func:`build_directory_move_plan` derives each file's new position from
``relative_to(source_path)``.  A symlink inside the directory that points
outside it resolves to a path with no position relative to the source, so the
planner raised ``ValueError`` and the command died with a traceback and exit
``1`` -- indistinguishable to a wrapper from a tool crash, for what is a usage
problem.  Containment itself never broke: both ends of the move are checked
against the project before anything is read, planned or written.

The escape is now refused at the moment of resolution, with the same taxonomy
as every other boundary-crossing move: ``TargetOutsideProjectError``, exit
``2``, message naming the link, its target and the source directory, and
nothing moved.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.move.planning import collect_source_files
from amussis.base.exception_sets import EXIT_USAGE, TargetOutsideProjectError

REPO_ROOT = Path(__file__).resolve().parents[3]


def _pkg_with_links(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A project whose ``pkg`` holds a real module and a link to an outside one.

    Returns ``(project, pkg, outside_file)``.  The outside module is a real
    file, so the old failure mode was reachable: the link resolved, entered the
    plan, and had no relative position inside ``pkg``.
    """
    project = tmp_path / "project"
    pkg = project / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    outside = tmp_path / "shared"
    outside.mkdir()
    outside_file = outside / "util.py"
    outside_file.write_text("VALUE = 42\n", encoding="utf-8")
    (pkg / "util.py").symlink_to(outside_file)
    return project, pkg, outside_file


# ---------------------------------------------------------------------------
# Collection: where the escape is caught
# ---------------------------------------------------------------------------


def test_an_escaping_symlink_is_refused_not_planned(tmp_path: Path) -> None:
    """A link out of the source directory comes out as a usage refusal.

    The message names all three paths the caller needs: the link as it was
    typed, the target it hides, and the directory being moved.  Neither file is
    touched -- a refusal is not a write, and certainly not a move.
    """
    project, pkg, outside_file = _pkg_with_links(tmp_path)

    with pytest.raises(TargetOutsideProjectError) as excinfo:
        collect_source_files(pkg, [".py"])

    assert excinfo.value.exit_code == EXIT_USAGE
    assert excinfo.value.code == "usage"
    message = excinfo.value.message
    assert str(pkg / "util.py") in message, message
    assert str(outside_file) in message, message
    assert str(pkg) in message, message
    assert outside_file.read_text(encoding="utf-8") == "VALUE = 42\n"
    assert (pkg / "util.py").is_symlink()
    assert not (project / "pkg2").exists()


def test_a_link_that_stays_inside_the_source_dir_still_collects(
    tmp_path: Path,
) -> None:
    """Containment is about the target, not about the presence of a link.

    A link inside ``pkg`` that resolves inside ``pkg`` is a normal file for the
    planner: it is collected, and it resolves to the real file so the plan
    rewrites the file once under each spelling it appeared in.
    """
    project = tmp_path / "project"
    pkg = project / "pkg"
    pkg.mkdir(parents=True)
    real = pkg / "mod.py"
    real.write_text("def f():\n    return 1\n", encoding="utf-8")
    (pkg / "alias.py").symlink_to(real)

    collected = collect_source_files(pkg, [".py"])

    assert set(collected) == {str(real.resolve())}
    assert len(collected) == 2


def test_a_dangling_link_does_not_abort_collection(tmp_path: Path) -> None:
    """A link to nothing is skipped, the same as a missing file.

    ``is_file()`` follows the link and is ``False`` for a dangling one, so it
    never reaches the resolve that would have to judge it.  Skipping is right
    here: there is no file to move, and nothing outside the directory is
    involved.
    """
    project = tmp_path / "project"
    pkg = project / "pkg"
    pkg.mkdir(parents=True)
    real = pkg / "mod.py"
    real.write_text("def f():\n    return 1\n", encoding="utf-8")
    (pkg / "gone.py").symlink_to(tmp_path / "nowhere.py")

    collected = collect_source_files(pkg, [".py"])

    assert collected == [str(real.resolve())]


def test_a_symlink_loop_does_not_abort_collection(tmp_path: Path) -> None:
    """A link loop is skipped rather than resolved.

    ``Path.resolve`` raises ``RuntimeError`` on a loop under Python
    3.11/3.12, and the loop is repository-shippable, so the resolve must never
    be reached for it.  ``is_file()`` is ``False`` for a loop, which is what
    keeps the command out of a traceback.
    """
    project = tmp_path / "project"
    pkg = project / "pkg"
    pkg.mkdir(parents=True)
    real = pkg / "mod.py"
    real.write_text("def f():\n    return 1\n", encoding="utf-8")
    (pkg / "a.py").symlink_to(pkg / "b.py")
    (pkg / "b.py").symlink_to(pkg / "a.py")

    collected = collect_source_files(pkg, [".py"])

    assert collected == [str(real.resolve())]


def test_a_symlinked_directory_is_not_walked_out_of_the_source(
    tmp_path: Path,
) -> None:
    """A link to a whole outside directory contributes no files.

    ``rglob`` does not descend symlinked directories, so the modules under the
    linked directory never enter the collection and have no position in the
    plan.  Pinned so that a future ``follow_symlinks`` walk cannot silently
    start moving another tree's files.
    """
    project = tmp_path / "project"
    pkg = project / "pkg"
    pkg.mkdir(parents=True)
    real = pkg / "mod.py"
    real.write_text("def f():\n    return 1\n", encoding="utf-8")
    outside = tmp_path / "shared"
    outside.mkdir()
    (outside / "helper.py").write_text("HELP = 1\n", encoding="utf-8")
    (pkg / "ext").symlink_to(outside)

    collected = collect_source_files(pkg, [".py"])

    assert collected == [str(real.resolve())]


# ---------------------------------------------------------------------------
# The move itself: nothing is planned, nothing is applied
# ---------------------------------------------------------------------------


class _FakeLang:
    extensions = [".py"]
    default_src = "."

    @staticmethod
    def build_dep_graph(_path):
        return {}


class _FakeMoveMod:
    @staticmethod
    def find_replacements(_source, _dest, _graph):
        raise AssertionError("the escaping source must never reach planning")

    @staticmethod
    def find_self_replacements(_source, _dest, _graph):
        raise AssertionError("the escaping source must never reach planning")


def test_run_directory_move_refuses_before_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal happens while collecting, so no import rewrite is computed.

    ``find_replacements`` raising here is the point of the pin: a plan that
    covered the real file but not the escaped one would leave imports pointing
    at a module the move never carried.
    """
    from amussis.app.commands.move import directory as directory_mod

    project, pkg, outside_file = _pkg_with_links(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        directory_mod,
        "resolve_lang",
        lambda _args: type("L", (), {"name": "python"})(),
    )
    monkeypatch.setattr(directory_mod.lang_mod, "get_lang", lambda _n: _FakeLang())
    monkeypatch.setattr(
        directory_mod, "load_lang_move_module", lambda _n: _FakeMoveMod()
    )

    args = SimpleNamespace(dest="pkg2", dry_run=True, lang="python")
    with pytest.raises(TargetOutsideProjectError) as excinfo:
        directory_mod.run_directory_move(args, str(pkg), lambda p: str(project / p))

    assert excinfo.value.exit_code == EXIT_USAGE
    assert str(outside_file) in excinfo.value.message
    assert pkg.is_dir()
    assert (pkg / "util.py").is_symlink()
    assert not (project / "pkg2").exists()


# ---------------------------------------------------------------------------
# End to end: the exit code a wrapper sees
# ---------------------------------------------------------------------------


def _cli_env(root: Path) -> dict[str, str]:
    """A child environment rooted entirely inside *root*."""
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def test_the_cli_refuses_the_escape_with_exit_two_and_no_traceback(
    tmp_path: Path,
) -> None:
    """End to end: ``move`` on an escaping source exits ``2``, not ``1``.

    Before the fix the child printed a ``ValueError: '…' is not in the subpath
    of …`` traceback.  Exit ``1`` is the code for "the command ran and failed",
    so every wrapper reading ``== 0`` / ``!= 0`` saw a crash it could not
    classify; ``2`` says "fix the invocation and retry".
    """
    project, pkg, outside_file = _pkg_with_links(tmp_path)

    result = subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [
            sys.executable,
            "-B",
            "-m",
            "amussis",
            "--lang",
            "python",
            "move",
            "pkg",
            "pkg2",
            "--dry-run",
        ],
        cwd=project,
        env=_cli_env(project),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )

    transcript = result.stdout + result.stderr
    assert result.returncode == EXIT_USAGE, transcript
    assert "Traceback" not in transcript, transcript
    assert "ValueError" not in transcript, transcript
    assert str(outside_file) in transcript, transcript
    # Nothing moved and nothing outside the directory was rewritten.
    assert pkg.is_dir()
    assert (pkg / "util.py").is_symlink()
    assert outside_file.read_text(encoding="utf-8") == "VALUE = 42\n"
    assert not (project / "pkg2").exists()
