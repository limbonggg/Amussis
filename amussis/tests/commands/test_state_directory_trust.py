"""A project's ``.amussis`` must not lead out of the project.

Every state artifact is written under ``<project>/.amussis``. A symlinked
*file* is replaced rather than followed, but a symlinked *directory* is
followed: a repository that ships ``.amussis -> /somewhere/else`` used to
turn one scan into eight files written outside the project, at names the
repository chooses. Measured before the check, then again after it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from amussis import cli as cli_mod
from amussis.base.exception_sets import EXIT_BLOCKED, UntrustedStateDirectoryError


def _project(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    return project, outside


def test_link_out_of_the_project_is_refused(tmp_path):
    project, outside = _project(tmp_path)
    (project / ".amussis").symlink_to(outside, target_is_directory=True)

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert str(project.resolve()) in message
    assert str(outside.resolve()) in message
    assert excinfo.value.exit_code == EXIT_BLOCKED


def test_plain_directory_is_the_normal_case(tmp_path):
    project, _ = _project(tmp_path)
    (project / ".amussis").mkdir()
    cli_mod._refuse_untrusted_state_dir(project)


def test_absent_directory_is_allowed(tmp_path):
    project, _ = _project(tmp_path)
    cli_mod._refuse_untrusted_state_dir(project)


def test_link_inside_the_project_is_allowed(tmp_path):
    project, _ = _project(tmp_path)
    (project / "store").mkdir()
    (project / ".amussis").symlink_to(project / "store", target_is_directory=True)
    cli_mod._refuse_untrusted_state_dir(project)


def test_dangling_link_is_refused(tmp_path):
    # ``mkdir(exist_ok=True)`` on a dangling link raises FileExistsError, so a
    # bare scan used to die with a traceback instead of naming the cause.
    project, _ = _project(tmp_path)
    (project / ".amussis").symlink_to(project / "missing", target_is_directory=True)
    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)
    assert "does not point at an existing directory" in str(excinfo.value)


def test_link_to_a_file_is_refused(tmp_path):
    project, _ = _project(tmp_path)
    (project / "notadir").write_text("x", encoding="utf-8")
    (project / ".amussis").symlink_to(project / "notadir")
    with pytest.raises(UntrustedStateDirectoryError):
        cli_mod._refuse_untrusted_state_dir(project)


def test_cli_refuses_before_writing_anything(tmp_path, monkeypatch):
    project, outside = _project(tmp_path)
    (project / "pyproject.toml").write_text('[project]\nname="p"\n', encoding="utf-8")
    (project / "p.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (project / ".amussis").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "scan", "--no-badge"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    assert list(outside.iterdir()) == []
    assert not (project / "scorecard.png").exists()


def test_a_symlinked_child_file_is_refused(tmp_path):
    # The progression log is appended with plain ``open(..., "a")``, which
    # follows a link. Measured before this check: a scan appended 16,397 bytes
    # to an outside file through ``.amussis/progression.jsonl``.
    project, outside = _project(tmp_path)
    (project / ".amussis").mkdir()
    (outside / "progression.jsonl").write_text("", encoding="utf-8")
    (project / ".amussis" / "progression.jsonl").symlink_to(
        outside / "progression.jsonl"
    )

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    message = str(excinfo.value)
    assert "an entry leads outside the project" in message
    assert "progression.jsonl" in message
    assert excinfo.value.exit_code == EXIT_BLOCKED


def test_a_symlinked_child_directory_is_refused(tmp_path):
    # ``review --external-start`` creates packet directories with
    # ``mkdir(parents=True, exist_ok=True)``, which accepts a link.
    project, outside = _project(tmp_path)
    (project / ".amussis").mkdir()
    (project / ".amussis" / "review_packets").symlink_to(
        outside, target_is_directory=True
    )

    with pytest.raises(UntrustedStateDirectoryError):
        cli_mod._refuse_untrusted_state_dir(project)


def test_a_child_link_inside_the_project_is_allowed(tmp_path):
    project, _ = _project(tmp_path)
    (project / ".amussis").mkdir()
    (project / "store").mkdir()
    (project / ".amussis" / "progression.jsonl").symlink_to(
        project / "store" / "progression.jsonl"
    )
    cli_mod._refuse_untrusted_state_dir(project)


def test_the_plugins_entry_is_not_a_containment_exemption(tmp_path):
    # Plugin files are read for trust decisions and executed only under the
    # operator's trust flag, but the ``plugins`` directory entry itself is
    # repository-shippable. Operator scope is therefore not an exemption from
    # the containment boundary.
    project, outside = _project(tmp_path)
    (project / ".amussis").mkdir()
    (project / ".amussis" / "plugins").symlink_to(outside, target_is_directory=True)
    with pytest.raises(UntrustedStateDirectoryError):
        cli_mod._refuse_untrusted_state_dir(project)


def test_a_regular_file_is_refused_without_a_traceback(tmp_path):
    # A Windows checkout with ``core.symlinks=false`` produces exactly this
    # shape from a repo-shipped link; it used to die in ``mkdir`` with a bare
    # ``FileExistsError``.
    project, _ = _project(tmp_path)
    (project / ".amussis").write_text("not a directory", encoding="utf-8")

    with pytest.raises(UntrustedStateDirectoryError) as excinfo:
        cli_mod._refuse_untrusted_state_dir(project)

    assert "it is a file, not a directory" in str(excinfo.value)


def test_a_symlink_loop_is_refused(tmp_path):
    project, _ = _project(tmp_path)
    (project / ".amussis").symlink_to(project / ".amussis")

    with pytest.raises(UntrustedStateDirectoryError):
        cli_mod._refuse_untrusted_state_dir(project)


def test_cli_refuses_a_symlinked_child_before_writing(tmp_path, monkeypatch):
    project, outside = _project(tmp_path)
    (project / "pyproject.toml").write_text('[project]\nname="p"\n', encoding="utf-8")
    (project / "p.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (project / ".amussis").mkdir()
    (outside / "progression.jsonl").write_text("", encoding="utf-8")
    (project / ".amussis" / "progression.jsonl").symlink_to(
        outside / "progression.jsonl"
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "scan", "--no-badge"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    assert (outside / "progression.jsonl").read_text(encoding="utf-8") == ""
