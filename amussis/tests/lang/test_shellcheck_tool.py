"""The bash shellcheck helper must not forward a truncated report."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import BoundedCompletedProcess
from amussis.languages._framework.generic_parts import tool_runner as tool_runner_mod
from amussis.languages._framework.generic_parts.tool_factories import make_tool_phase
from amussis.languages.bash import shellcheck_tool


def _stub_environment(
    monkeypatch,
    tmp_path: Path,
    *,
    result: BoundedCompletedProcess[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        shellcheck_tool, "resolve_tool_path", lambda name, root: "/usr/bin/shellcheck"
    )
    monkeypatch.setattr(
        shellcheck_tool, "find_source_files", lambda root, suffixes: ["a.sh"]
    )
    monkeypatch.setattr(shellcheck_tool, "run_bounded", lambda *args, **kwargs: result)


def test_truncated_run_is_refused_instead_of_parsed_as_complete(
    monkeypatch, tmp_path, capsys
) -> None:
    """A capped report parses as if complete: forward no partial stdout.

    The outer runner records reduced coverage from a non-zero exit with no
    output; the inner prefix alone fits the outer cap, so the truncation flag
    is the only evidence the report is incomplete.
    """
    _stub_environment(
        monkeypatch,
        tmp_path,
        result=BoundedCompletedProcess(
            ["shellcheck"], 1, stdout="a.sh:1:1: warning: partial", output_truncated=True
        ),
    )

    code = shellcheck_tool.main()

    out, err = capsys.readouterr()
    assert code != 0
    assert out == ""
    assert "truncated" in err


def test_complete_run_forwards_output_and_exit_code(monkeypatch, tmp_path, capsys) -> None:
    _stub_environment(
        monkeypatch,
        tmp_path,
        result=BoundedCompletedProcess(
            ["shellcheck"], 1, stdout="a.sh:1:1: warning: quoted", stderr=""
        ),
    )

    assert shellcheck_tool.main() == 1
    out, err = capsys.readouterr()
    assert out == "a.sh:1:1: warning: quoted"
    assert err == ""


def test_unsafe_batch_shim_invocation_is_reported_without_crash(
    monkeypatch, tmp_path, capsys
) -> None:
    _stub_environment(
        monkeypatch,
        tmp_path,
        result=BoundedCompletedProcess(["shellcheck"], 0, "", ""),
    )

    def _refuse(*args, **kwargs):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    monkeypatch.setattr(shellcheck_tool, "run_bounded", _refuse)

    code = shellcheck_tool.main()

    out, err = capsys.readouterr()
    assert code != 0
    assert out == ""
    assert "batch shim invocation refused" in err


def test_missing_shellcheck_reports_not_found(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(shellcheck_tool, "resolve_tool_path", lambda name, root: None)

    code = shellcheck_tool.main()

    out, err = capsys.readouterr()
    assert code == 127
    assert out == ""
    assert "shellcheck not found on PATH" in err


def test_shellcheck_missing_and_failing_are_classified_distinctly(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.chdir(tmp_path)
    phase = make_tool_phase(
        "shellcheck", "/bin/true", "gnu", "shellcheck_warning", 2
    )

    def _run(result: subprocess.CompletedProcess[str]):
        monkeypatch.setattr(
            tool_runner_mod, "run_bounded", lambda *_args, **_kwargs: result
        )
        lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
        issues, signals = phase.run(tmp_path, lang)
        return issues, signals, lang

    missing_issues, missing_signals, missing_lang = _run(
        subprocess.CompletedProcess(
            "shellcheck",
            127,
            stdout="",
            stderr="shellcheck not found on PATH outside the project root",
        )
    )
    assert missing_issues == []
    assert missing_signals == {}
    missing_record = missing_lang.detector_coverage["shellcheck_warning"]
    assert missing_record["reason"] == "tool_not_found"
    assert "tool not found" in missing_record["summary"]
    assert "unparsed" not in missing_record["summary"]

    failing_issues, failing_signals, failing_lang = _run(
        subprocess.CompletedProcess(
            "shellcheck", 3, stdout="unexpected output\n", stderr=""
        )
    )
    assert failing_issues == []
    assert failing_signals == {}
    failing_record = failing_lang.detector_coverage["shellcheck_warning"]
    assert failing_record["reason"] == "tool_failed_unparsed_output"
