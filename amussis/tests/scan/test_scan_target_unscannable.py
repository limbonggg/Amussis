"""A marker names a language; it does not prove the target holds that language.

Measured before this suite existed: a directory holding only ``pyproject.toml``
resolved to ``python``, the finder returned zero files, and the scan reported
``overall 100.0/100 ... strict 100.0/100`` with "target 85.0 reached!" -- a
perfect score for code nobody read.  ``--by-language`` refused the same
directory with ``EXIT_BLOCKED``, so the two entry points disagreed about one
target.  These tests pin the agreement.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import cli as cli_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.scan.workflow import (
    ScanStateContractError,
    ScanTargetUnscannableError,
    _refuse_when_target_has_no_source_files,
    prepare_scan_runtime,
)
from amussis.base.exception_sets import EXIT_BLOCKED
from amussis.base.runtime_state import RuntimeContext, runtime_scope


def _scan_args(path: Path, *, lang: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        path=str(path),
        runtime=CommandRuntime(config={}, state={}, state_path=path / "state.json"),
        lang=lang,
        reset_subjective=False,
        skip_slow=False,
        profile=None,
    )


def test_marker_only_target_is_refused_and_blames_neither_language_nor_score(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\n', encoding="utf-8")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanTargetUnscannableError) as excinfo:
            prepare_scan_runtime(_scan_args(tmp_path))

    message = str(excinfo.value)
    # AC2: the user can tell the marker was seen and the files were not.
    assert "No python source files under" in message
    assert str(tmp_path) in message
    assert "marker files" in message
    # AC3: a refused precondition, identical to --by-language.
    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert isinstance(excinfo.value, ScanStateContractError)


def test_marker_with_a_source_file_still_scans(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\n', encoding="utf-8")
    (tmp_path / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        scan_runtime = prepare_scan_runtime(_scan_args(tmp_path))

    assert scan_runtime.path == tmp_path


def test_no_language_detected_also_uses_blocked_exit(tmp_path):
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanTargetUnscannableError) as excinfo:
            prepare_scan_runtime(_scan_args(tmp_path))

    assert "Could not detect a language" in str(excinfo.value)
    assert excinfo.value.exit_code == EXIT_BLOCKED


def test_bad_path_stays_a_usage_error(tmp_path):
    target = tmp_path / "src.rs"
    target.write_text("fn main() {}\n", encoding="utf-8")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(ScanStateContractError) as excinfo:
            prepare_scan_runtime(_scan_args(target))

    # Malformed input is genuinely a usage error; only a well-formed but empty
    # target earns EXIT_BLOCKED.
    assert not isinstance(excinfo.value, ScanTargetUnscannableError)
    assert getattr(excinfo.value, "exit_code", 2) == 2


def test_language_without_a_file_finder_is_not_refused(tmp_path):
    # Emptiness cannot be proved without a finder; refusing would reject the
    # target on a fact that was never established.
    _refuse_when_target_has_no_source_files(SimpleNamespace(name="python"), tmp_path)


def test_finder_failure_is_not_treated_as_emptiness(tmp_path):
    def exploding_finder(path):
        raise OSError("permission denied")

    _refuse_when_target_has_no_source_files(
        SimpleNamespace(name="python", file_finder=exploding_finder), tmp_path
    )


def test_cli_refuses_marker_only_target_without_writing_state(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "pyproject.toml").write_text('[project]\nname="m"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["amussis", "scan"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    printed = capsys.readouterr().out
    # AC1: no score, no header, no "target reached".
    assert "100.0" not in printed
    assert "target 85.0 reached" not in printed
    assert not (tmp_path / ".amussis").exists()


def test_default_path_probes_root_when_no_language_is_detected(tmp_path, monkeypatch):
    """Never blame a ``<root>/src`` the user did not name."""
    monkeypatch.setattr(cli_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(cli_mod, "resolve_lang", lambda args: None)
    args = SimpleNamespace(path=None, command="scan")

    cli_mod._resolve_default_path(args)

    assert Path(args.path) == tmp_path


def test_default_path_keeps_the_language_convention_when_it_exists(tmp_path, monkeypatch):
    lang_src = tmp_path / "src"
    lang_src.mkdir()
    monkeypatch.setattr(cli_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(
        cli_mod, "resolve_lang", lambda args: SimpleNamespace(default_src="src")
    )
    args = SimpleNamespace(path=None, command="scan")

    cli_mod._resolve_default_path(args)

    assert Path(args.path) == lang_src
