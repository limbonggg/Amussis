"""Ktlint JSON, fixer selection and bounded formatting regressions."""

from __future__ import annotations

import argparse
import json
import shutil
import stat
import subprocess

import pytest

from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.exec_resolution import shim_command_line
from amussis.base.process_runner import BoundedCompletedProcess
from amussis.base.runtime_state import runtime_scope
from amussis.languages import get_lang
from amussis.languages._framework.generic_parts.parsers import (
    PARSERS,
    ToolParserError,
)


def _report(filename="Example.kt"):
    return json.dumps([{"file": filename, "errors": [
        {"line": 1, "column": 12, "message": "Unexpected whitespace", "rule": "standard:parameter-list-spacing"},
        {"line": 1, "column": 12, "message": "Unexpected spacing after (", "rule": "standard:paren-spacing"},
    ]}])


def test_nested_ktlint_errors_have_distinct_identities(tmp_path):
    assert "ktlint" in PARSERS
    entries = PARSERS["ktlint"](_report(), tmp_path)
    assert len(entries) == 2
    assert [entry["file"] for entry in entries] == ["Example.kt", "Example.kt"]
    assert [entry["line"] for entry in entries] == [1, 1]
    assert entries[0]["id"] != entries[1]["id"]
    assert entries[0]["detail"]["column"] == 12
    assert entries[0]["detail"]["rule"] == "standard:parameter-list-spacing"


@pytest.mark.parametrize("output", ["not JSON", "WARN message\n[]", "{}", '[{"file":"Example.kt","errors":{}}]'])
def test_malformed_ktlint_output_is_not_treated_as_clean(tmp_path, output):
    assert "ktlint" in PARSERS
    with pytest.raises(ToolParserError):
        PARSERS["ktlint"](output, tmp_path)


def test_empty_ktlint_output_is_clean(tmp_path):
    assert "ktlint" in PARSERS
    assert PARSERS["ktlint"]("[]", tmp_path) == []


def test_kotlin_only_selects_registered_fixer(monkeypatch):
    from amussis.app.commands.autofix import fixer_selection
    from amussis.engine._work_queue.helpers import primary_command_for_issue

    lang = get_lang("kotlin")
    monkeypatch.setattr(fixer_selection, "resolve_lang", lambda args: lang)
    _, fixer = fixer_selection.resolve_fixer_config(argparse.Namespace(), "ktlint-violation")
    assert fixer is lang.fixers["ktlint-violation"]
    assert primary_command_for_issue(
        {"id": "k1", "detector": "ktlint_violation"}, supported_fixers=set(lang.fixers),
    ) == "amussis autofix ktlint-violation --dry-run"
    with pytest.raises(CommandError, match="Unknown fixer: unused-imports"):
        fixer_selection.resolve_fixer_config(argparse.Namespace(), "unused-imports")


@pytest.fixture
def kotlin_project(tmp_path):
    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        runtime.exclusions = ("generated",)
        files = {}
        for name in ("Example.kt", "Other.kt", "generated/Bindings.kt", "build/Generated.kt", "odd[1].kt"):
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fun sample( ){println("hello")}\n')
            files[name] = path
        yield tmp_path, files


def test_formatter_never_receives_excluded_or_unselected_files(kotlin_project, monkeypatch):
    from amussis.languages.kotlin import fixers

    root, files = kotlin_project
    calls = []
    original = {name: path.read_bytes() for name, path in files.items()}
    original_mode = stat.S_IMODE(files["Example.kt"].stat().st_mode)
    formatted = 'fun sample() {\n    println("hello")\n}\n'

    def run(argv, **kwargs):
        calls.append(argv)
        assert "--stdin" in argv
        assert "--log-level=none" in argv
        assert argv[argv.index("--stdin-path") + 1] == str(files["Example.kt"])
        return subprocess.CompletedProcess(argv, 0, formatted if "--format" in argv else "", "[]")

    monkeypatch.setattr(
        fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    fixer = fixers.make_ktlint_fixer(get_lang("kotlin").file_finder, run_subprocess=run)
    entries = [{"file": str(files[name]), "line": 1} for name in (
        "Example.kt", "generated/Bindings.kt", "build/Generated.kt",
    )]
    result = fixer.fix(entries)
    assert len(calls) == 2
    assert len(result.entries) == 1
    assert result.skip_reasons == {"excluded_file": 2}
    assert files["Example.kt"].read_text() == formatted
    assert stat.S_IMODE(files["Example.kt"].stat().st_mode) == original_mode
    for name in ("Other.kt", "generated/Bindings.kt", "build/Generated.kt", "odd[1].kt"):
        assert files[name].read_bytes() == original[name]


@pytest.mark.parametrize("failure", ["empty", "bad-json", "timeout", "missing-tool"])
def test_formatter_failures_preserve_source(kotlin_project, failure, monkeypatch):
    from amussis.languages.kotlin import fixers

    root, files = kotlin_project
    source = files["Example.kt"]
    original = source.read_bytes()

    def run(argv, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, 120)
        if failure == "missing-tool":
            raise FileNotFoundError("ktlint")
        stdout = "" if failure == "empty" else "fun sample() = Unit\n"
        return subprocess.CompletedProcess(argv, 0, stdout, "not JSON")

    monkeypatch.setattr(
        fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    fixer = fixers.make_ktlint_fixer(get_lang("kotlin").file_finder, run_subprocess=run)
    result = fixer.fix(
        [{"file": str(source), "line": 1}],
    )
    assert result.entries == []
    assert result.skip_reasons == {"tool_failed": 1}
    assert source.read_bytes() == original


def _fail_ktlint(monkeypatch, exc):
    """Make the ktlint invocation in ``run_tool_result`` raise *exc*."""
    from amussis.languages._framework.generic_parts import tool_runner

    def run(argv, **kwargs):
        del argv, kwargs
        raise exc

    monkeypatch.setattr(tool_runner, "run_bounded", run)

def test_failed_ktlint_is_refused_for_a_detect_command(kotlin_project, monkeypatch):
    """`detect ktlint_violation` must not report a tool failure as clean.

    ``detect`` discarded ``run_tool_result.status``, so a missing or crashing
    ktlint printed "No ktlint_violation findings." and exited 0 -- a tree it
    never checked read as clean.
    """
    root, _ = kotlin_project
    _fail_ktlint(monkeypatch, FileNotFoundError("ktlint"))

    detect = get_lang("kotlin").detect_commands["ktlint_violation"]

    with pytest.raises(CommandError) as exc_info:
        detect(argparse.Namespace(path=str(root)))

    message = exc_info.value.message
    assert "tool_not_found" in message
    assert "NOT a clean result" in message
    assert "ktlint --reporter=json" in message
    assert exc_info.value.exit_code == 1

def test_failed_ktlint_is_tolerated_for_a_fixer(kotlin_project, monkeypatch):
    """The fixer re-runs ``detect`` with a Path and must not raise.

    It needs the entry list to decide whether its fix worked; a refusal there
    would abort the whole autofix run instead of skipping one file.
    """
    root, _ = kotlin_project
    _fail_ktlint(monkeypatch, FileNotFoundError("ktlint"))

    fixer = get_lang("kotlin").fixers["ktlint-violation"]

    assert fixer.detect(root) == []


def test_detect_outside_the_project_root_is_refused(
    kotlin_project, monkeypatch, tmp_path_factory
):
    """A scan path outside the project root filtered every violation to ``[]``.

    ``eligible_files`` builds ``root / filename`` and drops anything that does
    not resolve inside the root, while discovery states paths relative to the
    root -- so a ``--path`` outside it made every finding ineligible and the
    command reported "No ktlint_violation findings." for a tree ktlint had just
    reported on. ``status`` was ``"ok"``, so the failure guard could not see it.
    """
    root, _ = kotlin_project
    outside = tmp_path_factory.mktemp("elsewhere")
    (outside / "Example.kt").write_text("fun sample( ){}\n")

    def run(argv, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(argv, 0, _report(str(outside / "Example.kt")), "")

    from amussis.languages._framework.generic_parts import tool_runner

    monkeypatch.setattr(tool_runner, "run_bounded", run)
    monkeypatch.setattr(
        tool_runner,
        "resolve_tool_path",
        lambda *_a, **_k: "/usr/bin/ktlint",
    )
    detect = get_lang("kotlin").detect_commands["ktlint_violation"]

    with pytest.raises(UsageError) as exc_info:
        detect(argparse.Namespace(path=str(outside)))

    message = exc_info.value.message
    assert "outside the project root" in message
    assert "would look clean" in message
    assert exc_info.value.exit_code == 2
    assert root is not None


def test_detect_inside_the_project_root_reports_findings(kotlin_project, monkeypatch):
    """The refusal must not swallow the working case."""
    root, _ = kotlin_project

    def run(argv, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(argv, 0, _report("Example.kt"), "")

    from amussis.languages._framework.generic_parts import tool_runner

    monkeypatch.setattr(tool_runner, "run_bounded", run)
    monkeypatch.setattr(
        tool_runner,
        "resolve_tool_path",
        lambda *_a, **_k: "/usr/bin/ktlint",
    )
    detect = get_lang("kotlin").detect_commands["ktlint_violation"]

    entries = detect(argparse.Namespace(path=str(root)))

    assert len(entries) == 2
    assert entries[0]["file"] == str((root / "Example.kt").resolve())

@pytest.mark.parametrize(
    ("returncode", "expect_error"),
    [(1, False), (2, True)],
)
def test_detect_uses_ktlint_accepted_exit_codes(
    kotlin_project, monkeypatch, returncode, expect_error
):
    root, _ = kotlin_project

    def run(argv, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(
            argv, returncode, _report("Example.kt"), ""
        )

    from amussis.languages._framework.generic_parts import tool_runner

    monkeypatch.setattr(tool_runner, "run_bounded", run)
    monkeypatch.setattr(
        tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    detect = get_lang("kotlin").detect_commands["ktlint_violation"]

    if expect_error:
        with pytest.raises(CommandError) as exc_info:
            detect(argparse.Namespace(path=str(root)))
        assert "tool_failed" in exc_info.value.message
    else:
        entries = detect(argparse.Namespace(path=str(root)))
        assert len(entries) == 2


def test_concurrent_source_change_is_preserved(kotlin_project, monkeypatch):
    from amussis.languages.kotlin import fixers

    root, files = kotlin_project
    source = files["Example.kt"]
    edited = "fun changed() = Unit\n"

    def run(argv, **kwargs):
        source.write_text(edited)
        return subprocess.CompletedProcess(argv, 0, "fun sample() = Unit\n" if "--format" in argv else "", "[]")

    monkeypatch.setattr(fixers, "run_bounded", run)
    monkeypatch.setattr(
        fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    result = get_lang("kotlin").fixers["ktlint-violation"].fix(
        [{"file": str(source), "line": 1}],
    )
    assert result.entries == []
    assert result.skip_reasons == {"file_changed": 1}
    assert source.read_text() == edited


def test_format_pass_output_truncation_is_tool_failed(kotlin_project, monkeypatch):
    from amussis.languages.kotlin import fixers

    root, files = kotlin_project
    source = files["Example.kt"]
    original = source.read_bytes()
    seen_inputs: list = []

    def run(argv, **kwargs):
        seen_inputs.append(kwargs.get("input"))
        return BoundedCompletedProcess(
            argv, 0, "fun sample() = Unit\n", "", output_truncated=True
        )

    monkeypatch.setattr(fixers, "run_bounded", run)
    monkeypatch.setattr(fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint")
    result = get_lang("kotlin").fixers["ktlint-violation"].fix(
        [{"file": str(source), "line": 1}]
    )
    # Truncated formatting output must never be written or counted clean.
    assert seen_inputs == [original.decode("utf-8")]
    assert result.entries == []
    assert result.skip_reasons == {"tool_failed": 1}
    assert source.read_bytes() == original


def test_report_pass_truncation_is_tool_failed_and_stdin_threaded(
    kotlin_project, monkeypatch
):
    from amussis.languages.kotlin import fixers

    root, files = kotlin_project
    source = files["Example.kt"]
    original = source.read_bytes()
    seen_inputs: list = []

    def run(argv, **kwargs):
        seen_inputs.append(kwargs.get("input"))
        if "--format" in argv:
            return subprocess.CompletedProcess(argv, 0, "fun sample() = Unit\n", "")
        return BoundedCompletedProcess(argv, 0, "[]", "", output_truncated=True)

    monkeypatch.setattr(fixers, "run_bounded", run)
    monkeypatch.setattr(fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint")
    result = get_lang("kotlin").fixers["ktlint-violation"].fix(
        [{"file": str(source), "line": 1}]
    )
    # Pass 2 stdin is pass 1 stdout; a truncated JSON report is a tool
    # failure, never a clean "all violations removed" verdict.
    assert seen_inputs == [original.decode("utf-8"), "fun sample() = Unit\n"]
    assert result.entries == []
    assert result.skip_reasons == {"tool_failed": 1}
    assert source.read_bytes() == original


requires_ktlint = pytest.mark.skipif(shutil.which("ktlint") is None, reason="ktlint is not installed")


@requires_ktlint
def test_actual_ktlint_output_is_detected_and_exclusions_apply(kotlin_project):
    root, files = kotlin_project
    fixer = get_lang("kotlin").fixers["ktlint-violation"]
    entries = fixer.detect(root)
    assert entries
    assert {entry["file"] for entry in entries} == {
        str(files[name]) for name in ("Example.kt", "Other.kt", "odd[1].kt")
    }


@requires_ktlint
def test_format_only_selected_eligible_files_without_path_argument(kotlin_project):
    root, files = kotlin_project
    fixer = get_lang("kotlin").fixers["ktlint-violation"]
    original = {name: path.read_bytes() for name, path in files.items()}
    entries = [{"file": str(files[name]), "line": 1} for name in (
        "Example.kt", "odd[1].kt", "generated/Bindings.kt", "build/Generated.kt",
    )]
    result = fixer.fix(entries)
    assert {entry["file"] for entry in result.entries} == {str(files["Example.kt"]), str(files["odd[1].kt"])}
    for name in ("Example.kt", "odd[1].kt"):
        assert files[name].read_text() == 'fun sample() {\n    println("hello")\n}\n'
    for name in ("Other.kt", "generated/Bindings.kt", "build/Generated.kt"):
        assert files[name].read_bytes() == original[name]


@requires_ktlint
def test_dry_run_does_not_write(kotlin_project):
    root, files = kotlin_project
    source = files["Example.kt"]
    original = source.read_bytes()
    result = get_lang("kotlin").fixers["ktlint-violation"].fix(
        [{"file": str(source), "line": 1}], dry_run=True,
    )
    assert result.entries
    assert source.read_bytes() == original


@requires_ktlint
def test_invalid_kotlin_is_never_truncated(kotlin_project):
    root, files = kotlin_project
    source = files["Example.kt"]
    source.write_text("fun broken( {\n")
    original = source.read_bytes()
    result = get_lang("kotlin").fixers["ktlint-violation"].fix(
        [{"file": str(source), "line": 1}],
    )
    assert result.entries == []
    assert result.skip_reasons
    assert source.read_bytes() == original


@requires_ktlint
def test_uncorrectable_violations_are_not_auto_resolved(kotlin_project):
    root, files = kotlin_project
    source = files["Example.kt"]
    source.write_text('fun BAD_NAME() { println("hello") }\n')
    fixer = get_lang("kotlin").fixers["ktlint-violation"]
    entries = [entry for entry in fixer.detect(root) if entry["file"] == str(source)]
    assert entries
    result = fixer.fix(entries)
    assert len(result.entries) == 1
    assert "removed" not in result.entries[0]
    assert "remaining violations" in result.entries[0]["summary"]
    assert source.read_text() == 'fun BAD_NAME() {\n    println("hello")\n}\n'


def test_format_source_routes_both_passes_through_the_injected_runner(tmp_path, monkeypatch):
    """Both ktlint invocations share one runner door, not two bare subprocess calls."""
    from amussis.languages.kotlin import fixers

    filepath = tmp_path / "Sample.kt"
    calls = []

    def run(argv, **options):
        calls.append((list(argv), dict(options)))
        if "--format" in argv:
            return subprocess.CompletedProcess(argv, 0, "formatted\n", "")
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(
        fixers, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/ktlint"
    )
    result = fixers._format_source(
        filepath, "raw\n", tmp_path, run_subprocess=run
    )
    assert result == ("formatted\n", True)
    assert len(calls) == 2
    argv, options = calls[0]
    assert argv[0] == "/usr/bin/ktlint"
    assert "--format" in argv
    assert argv[argv.index("--stdin-path") + 1] == str(filepath)
    assert options["input"] == "raw\n"
    assert "--reporter=json" in calls[1][0]
    assert calls[1][1]["input"] == "formatted\n"


def test_format_source_wraps_ktlint_bat_at_runner_seam(tmp_path, monkeypatch):
    """ktlint.bat reaches the injected runner as one raw cmd.exe string.

    Fail-pre: both ktlint passes spawned the resolved shim bare — the
    Windows distribution ships ktlint.bat, a real WinError 193 arm.
    The consumer seam is pinned via the base ``shim_command_line``
    swap (never patch ``os.name`` — see base exec-resolution tests).
    """
    from amussis.languages.kotlin import fixers

    filepath = tmp_path / "Sample.kt"
    calls = []

    def run(argv, **options):
        calls.append(argv)
        if isinstance(argv, str) and "--format" in argv:
            return subprocess.CompletedProcess(argv, 0, "formatted\n", "")
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(
        fixers, "resolve_tool_path", lambda *_a, **_k: r"C:\Program Files\ktlint\ktlint.bat"
    )
    monkeypatch.setattr(fixers, "prepare_spawn_command", shim_command_line)
    result = fixers._format_source(filepath, "raw\n", tmp_path, run_subprocess=run)
    assert result == ("formatted\n", True)
    assert len(calls) == 2
    for spawn in calls:
        assert isinstance(spawn, str)
        assert spawn.startswith('cmd.exe /d /s /c "')
        assert '"C:\\Program Files\\ktlint\\ktlint.bat"' in spawn


def test_format_source_refuses_empty_formatter_output(tmp_path):
    """An empty formatter pass is not treated as valid output."""
    from amussis.languages.kotlin import fixers

    filepath = tmp_path / "Sample.kt"

    def empty_pass(argv, **options):
        return subprocess.CompletedProcess(argv, 0, "", "")

    assert fixers._format_source(filepath, "raw\n", tmp_path, run_subprocess=empty_pass) is None
