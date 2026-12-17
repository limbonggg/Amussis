"""Tests for amussis.languages.typescript.detectors.exports — dead exports detection."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import amussis.languages.typescript.detectors.exports as exports_mod
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.base.process_runner import BoundedCompletedProcess
from amussis.languages.typescript.detectors.knip_adapter import KnipRunStatus


def test_detect_dead_exports_returns_empty_when_knip_unavailable():
    """Returns ([], 0) when Knip is not installed / returns None."""
    with patch.object(
        exports_mod,
        "detect_with_knip_result",
        return_value=(None, KnipRunStatus("missing_tool", "knip is not installed")),
    ):
        entries, total = exports_mod.detect_dead_exports(Path("/tmp/fake"))
    assert entries == []
    assert total == 0


def test_detect_dead_exports_returns_measured_source_population(tmp_path):
    """A successful run reports the inspected source files, not the findings."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "utils.ts").write_text("export const a = 1;\n")
    (src / "api.ts").write_text("export const b = 2;\n")
    fake_entries = [
        {"file": "src/utils.ts", "name": "unused1", "line": 10, "kind": "export"},
        {"file": "src/utils.ts", "name": "unused2", "line": 20, "kind": "export"},
        {"file": "src/api.ts", "name": "oldFetch", "line": 5, "kind": "export"},
    ]
    with patch.object(
        exports_mod,
        "detect_with_knip_result",
        return_value=(fake_entries, KnipRunStatus("ok")),
    ):
        entries, total = exports_mod.detect_dead_exports(tmp_path)
    assert entries == fake_entries
    assert total == 2


def test_detect_dead_exports_empty_results(tmp_path):
    """A clean successful run still reports a positive measured population."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "utils.ts").write_text("export const a = 1;\n")
    with patch.object(
        exports_mod,
        "detect_with_knip_result",
        return_value=([], KnipRunStatus("ok")),
    ):
        entries, total = exports_mod.detect_dead_exports(tmp_path)
    assert entries == []
    assert total == 1


def test_detect_dead_exports_population_is_independent_of_findings(tmp_path):
    """Adding or removing export findings leaves the population unchanged."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("export const a = 1;\n")
    (tmp_path / "src" / "b.tsx").write_text("export const B = () => null;\n")
    finding = [{"file": "src/a.ts", "name": "dead", "line": 1, "kind": "export"}]
    with patch.object(
        exports_mod,
        "detect_with_knip_result",
        return_value=([], KnipRunStatus("ok")),
    ):
        _, clean_total = exports_mod.detect_dead_exports(tmp_path)
    with patch.object(
        exports_mod,
        "detect_with_knip_result",
        return_value=(finding, KnipRunStatus("ok")),
    ):
        entries, found_total = exports_mod.detect_dead_exports(tmp_path)
    assert entries == finding
    assert clean_total == found_total == 2


@pytest.mark.parametrize(
    "status",
    [
        KnipRunStatus("timeout", "knip timed out after 120s"),
        KnipRunStatus("parse_error", "knip output was not valid JSON"),
        KnipRunStatus("missing_tool", "knip is not installed"),
        KnipRunStatus("empty_output", "knip printed no JSON report"),
    ],
)
def test_detect_dead_exports_does_not_fabricate_population_on_knip_failure(
    tmp_path, status
):
    """A run that produced no report keeps zero population despite sources."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("export const a = 1;\n")
    with patch.object(
        exports_mod, "detect_with_knip_result", return_value=(None, status)
    ):
        entries, total = exports_mod.detect_dead_exports(tmp_path)
    assert entries == []
    assert total == 0


def _make_args(path: str = "/tmp/fake", json_output: bool = False, top: int = 10):
    return SimpleNamespace(path=path, json=json_output, top=top)


def test_cmd_exports_json_output(capsys):
    """--json flag produces valid JSON output with count and entries."""
    fake_entries = [
        {"file": "src/utils.ts", "name": "unused1", "line": 10, "kind": "export"},
    ]
    with patch.object(exports_mod, "detect_dead_exports_result", return_value=(fake_entries, 1, None)):
        exports_mod.cmd_exports(_make_args(json_output=True))

    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["count"] == 1
    assert len(parsed["entries"]) == 1
    assert parsed["entries"][0]["name"] == "unused1"


def test_cmd_exports_no_dead_exports(capsys):
    """Prints 'No dead exports found.' when result is empty."""
    with patch.object(exports_mod, "detect_dead_exports_result", return_value=([], 0, None)):
        exports_mod.cmd_exports(_make_args())

    out = capsys.readouterr().out
    assert "No dead exports found" in out


def test_cmd_exports_table_output(capsys):
    """Prints a table grouped by file when dead exports are found."""
    fake_entries = [
        {"file": "src/utils.ts", "name": "unusedA", "line": 10, "kind": "export"},
        {"file": "src/utils.ts", "name": "unusedB", "line": 20, "kind": "export"},
        {"file": "src/api.ts", "name": "oldFetch", "line": 5, "kind": "export"},
    ]
    with (
        patch.object(exports_mod, "detect_dead_exports_result", return_value=(fake_entries, 3, None)),
        patch.object(exports_mod, "rel", side_effect=lambda p: p),
        patch.object(exports_mod, "print_table") as mock_table,
    ):
        exports_mod.cmd_exports(_make_args())

    out = capsys.readouterr().out
    assert "Dead exports: 3 across 2 files" in out

    mock_table.assert_called_once()
    headers, rows, widths = mock_table.call_args[0]
    assert headers == ["File", "Count", "Exports"]
    assert len(rows) == 2
    assert rows[0][1] == "2"
    assert "unusedA" in rows[0][2]
    assert "unusedB" in rows[0][2]


def test_cmd_exports_table_respects_top_limit(capsys):
    """The --top flag limits how many files appear in the table."""
    fake_entries = [
        {"file": f"src/file{i}.ts", "name": f"export{i}", "line": i, "kind": "export"}
        for i in range(5)
    ]
    with (
        patch.object(exports_mod, "detect_dead_exports_result", return_value=(fake_entries, 5, None)),
        patch.object(exports_mod, "rel", side_effect=lambda p: p),
        patch.object(exports_mod, "print_table") as mock_table,
    ):
        exports_mod.cmd_exports(_make_args(top=2))

    mock_table.assert_called_once()
    _, rows, _ = mock_table.call_args[0]
    assert len(rows) == 2


def test_cmd_exports_truncates_export_names_over_five(capsys):
    """When a file has more than 5 dead exports, names are truncated."""
    fake_entries = [
        {"file": "src/big.ts", "name": f"exp{i}", "line": i, "kind": "export"}
        for i in range(8)
    ]
    with (
        patch.object(exports_mod, "detect_dead_exports_result", return_value=(fake_entries, 8, None)),
        patch.object(exports_mod, "rel", side_effect=lambda p: p),
        patch.object(exports_mod, "print_table") as mock_table,
    ):
        exports_mod.cmd_exports(_make_args())

    mock_table.assert_called_once()
    _, rows, _ = mock_table.call_args[0]
    assert len(rows) == 1
    names_col = rows[0][2]
    assert "exp0" in names_col
    assert "exp4" in names_col
    assert "(+3)" in names_col


def test_cmd_exports_prints_scanning_message(capsys):
    """Prints 'Scanning exports via Knip...' to stderr."""
    with patch.object(exports_mod, "detect_dead_exports_result", return_value=([], 0, None)):
        exports_mod.cmd_exports(_make_args())

    err = capsys.readouterr().err
    assert "Scanning exports via Knip" in err


def test_detect_dead_exports_result_reports_why_knip_could_not_run():
    """The reason names what was missing, not just "detector failed"."""
    status = KnipRunStatus("missing_tool", "knip is not installed in node_modules")
    with patch.object(exports_mod, "detect_with_knip_result", return_value=(None, status)):
        entries, total, reason = exports_mod.detect_dead_exports_result(Path("/tmp/fake"))
    assert entries == []
    assert total == 0
    assert reason is not None
    assert "knip is not installed" in reason

def test_detect_dead_exports_result_clean_run_has_no_reason(tmp_path):
    """Knip ran and found nothing: a genuine clean result with its population."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("export const a = 1;\n")
    with patch.object(
        exports_mod, "detect_with_knip_result", return_value=([], KnipRunStatus("ok"))
    ):
        entries, total, reason = exports_mod.detect_dead_exports_result(tmp_path)
    assert (entries, total, reason) == ([], 1, None)

def test_cmd_exports_refuses_when_knip_is_not_installed(tmp_path, capsys):
    """npx exists but no local knip — printing "No dead exports found." would lie."""
    with patch(
        "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
        return_value="/usr/bin/npx",
    ):
        with pytest.raises(CommandError) as excinfo:
            exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "knip" in excinfo.value.message
    assert "No dead exports found" not in capsys.readouterr().out

def test_cmd_exports_refuses_when_npx_is_missing(tmp_path):
    with patch(
        "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
        return_value=None,
    ):
        with pytest.raises(CommandError) as excinfo:
            exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "npx" in excinfo.value.message

def test_cmd_exports_refuses_on_unparseable_knip_output(tmp_path):
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(stdout="not-json", returncode=0)
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
        pytest.raises(CommandError) as excinfo,
    ):
        exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "knip" in excinfo.value.message

def test_cmd_exports_refuses_on_non_object_knip_report(tmp_path):
    """A JSON array is not a knip report; reading it as "no issues" would be a lie."""
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(stdout="[]", returncode=0)
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
        pytest.raises(CommandError) as excinfo,
    ):
        exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "JSON object" in excinfo.value.message

def test_cmd_exports_finds_knip_installed_at_the_project_root(tmp_path, capsys):
    """``detect`` hands over ``<root>/src``; npm installs knip at ``<root>``."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(stdout='{"issues": []}', returncode=0)
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ) as run_mock,
    ):
        exports_mod.cmd_exports(_make_args(path=str(src_dir)))

    assert "No dead exports found" in capsys.readouterr().out
    assert run_mock.call_args.kwargs["cwd"] == str(tmp_path)
    # Kill-resolution root is the run root (cwd), broader than the
    # scanned src subdir passed as the scan path.
    assert run_mock.call_args.kwargs["scan_root"] == tmp_path

def test_knip_spawn_passes_cmd_shim_as_direct_argv(tmp_path):
    """npx.CMD reaches the bounded runner as one direct argv element.

    The runner prepares the spawn internally, so the adapter seam
    must see the raw argv list — never a shell string — with the run
    root (cwd, broader than the scanned subdir) as the kill
    resolution root.
    """
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    captured: dict[str, object] = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(stdout='{"issues": []}', returncode=0)

    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value=r"C:\Program Files\nodejs\npx.CMD",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            side_effect=_fake_run,
        ),
    ):
        from amussis.languages.typescript.detectors.knip_adapter import _run_knip

        data, status, _root = _run_knip(src_dir)
    assert status.state == "ok"
    assert data == {"issues": []}
    argv = captured["cmd"]
    assert isinstance(argv, list)
    assert argv[0] == r"C:\Program Files\nodejs\npx.CMD"
    assert captured["kwargs"]["cwd"] == str(tmp_path)
    assert captured["kwargs"]["scan_root"] == tmp_path
    assert captured["kwargs"]["scan_root"] != src_dir
    assert captured["kwargs"].get("shell", False) is False


def test_knip_cmd_shim_becomes_cmd_exe_string_at_spawn(tmp_path, monkeypatch):
    """End to end through the real runner: npx.CMD argv → cmd.exe string.

    The runner's own ``prepare_spawn_command`` is forced to the base
    shim builder and ``Popen`` in the runner module is faked, pinning
    that the adapter hands the runner a direct argv list whose first
    element is the resolved .CMD path.
    """
    import amussis.base.process_runner as runner_mod
    from amussis.base.exec_resolution import shim_command_line

    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    captured: dict[str, object] = {}

    class _FakePopen:
        def __init__(self, cmd, **kwargs):
            captured["spawn"] = cmd
            self.returncode = 0
            self.stdout = None
            self.stderr = None
            self.stdin = None

        def communicate(self, input=None, timeout=None):
            return ('{"issues": []}', "")

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(runner_mod, "prepare_spawn_command", shim_command_line)
    monkeypatch.setattr(runner_mod.subprocess, "Popen", _FakePopen)
    with patch(
        "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
        return_value=r"C:\Program Files\nodejs\npx.CMD",
    ):
        from amussis.languages.typescript.detectors.knip_adapter import _run_knip

        data, status, _root = _run_knip(tmp_path)
    assert status.state == "ok"
    assert data == {"issues": []}
    spawn = captured["spawn"]
    assert isinstance(spawn, str)
    assert spawn.startswith('cmd.exe /d /s /c "')
    assert '"C:\\Program Files\\nodejs\\npx.CMD"' in spawn


def test_knip_truncated_output_is_error_not_clean(tmp_path):
    """A capped stdout is an incomplete report, not a clean/parse verdict."""
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = BoundedCompletedProcess(
        ["npx"], 0, '{"issues": []}', "", output_truncated=True
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        from amussis.languages.typescript.detectors.knip_adapter import _run_knip

        data, status, _root = _run_knip(tmp_path)
    assert data is None
    assert status.state == "error"
    assert "truncated" in status.detail


def test_knip_cap_is_raised_and_truncation_is_error_not_clean(
    tmp_path, monkeypatch
):
    """Within-cap parses; over-cap is a loud error, never a clean report."""
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    payload = '{"issues": []}'
    captured: dict[str, object] = {}

    def _capped_run(cmd, **kwargs):
        captured["cap"] = kwargs["max_output_bytes"]
        cap = kwargs["max_output_bytes"]
        return BoundedCompletedProcess(
            cmd, 0, payload[:cap], "", output_truncated=len(payload) > cap
        )

    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
        lambda *_a, **_k: "/usr/bin/npx",
    )
    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
        _capped_run,
    )
    from amussis.languages.typescript.detectors.knip_adapter import _run_knip

    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.knip_adapter.LARGE_MAX_OUTPUT_BYTES",
        1024,
    )
    data, status, _root = _run_knip(tmp_path)
    assert captured["cap"] == 1024
    assert status.state == "ok"
    assert data == {"issues": []}

    monkeypatch.setattr(
        "amussis.languages.typescript.detectors.knip_adapter.LARGE_MAX_OUTPUT_BYTES",
        4,
    )
    data, status, _root = _run_knip(tmp_path)
    assert captured["cap"] == 4
    assert data is None
    assert status.state == "error"
    assert "truncated" in status.detail
    assert status.coverage() is not None


def test_knip_report_paths_resolve_against_the_run_root(tmp_path):
    """Report paths are relative to the run root, not to the scan path twice."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(
        stdout=json.dumps(
            {
                "issues": [
                    {
                        "file": "src/index.ts",
                        "exports": [{"name": "dead", "pos": {"start": {"line": 2}}}],
                    }
                ]
            }
        ),
        returncode=1,
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        entries, _total, reason = exports_mod.detect_dead_exports_result(src_dir)

    assert reason is None
    assert len(entries) == 1
    reported = entries[0]["file"].replace("\\", "/")
    assert "src/src" not in reported
    assert reported.endswith("src/index.ts")

def test_cmd_exports_refuses_when_the_scan_path_does_not_exist(tmp_path):
    """A flat project has no ``src/``; scoping the report to it dropped every finding."""
    missing = tmp_path / "src"
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
        ) as run_mock,
        pytest.raises(CommandError) as excinfo,
    ):
        exports_mod.cmd_exports(_make_args(path=str(missing)))

    assert "not a directory" in excinfo.value.message
    assert f"--path {tmp_path}" in excinfo.value.message
    run_mock.assert_not_called()

def test_detect_dead_exports_stays_tolerant_of_a_missing_scan_path(tmp_path):
    """``scan`` must not die because the default source directory is absent."""
    entries, total = exports_mod.detect_dead_exports(tmp_path / "src")
    assert (entries, total) == ([], 0)

def test_detect_dead_exports_measures_a_flat_layout_given_the_root(tmp_path):
    """With ``--path`` naming the real tree, a src-less project is measured."""
    (tmp_path / "index.ts").write_text("export function unused() {}\n")
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(
        stdout=json.dumps(
            {
                "issues": [
                    {
                        "file": "index.ts",
                        "exports": [{"name": "unused", "pos": {"start": {"line": 1}}}],
                    }
                ]
            }
        ),
        returncode=1,
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        entries, total, reason = exports_mod.detect_dead_exports_result(tmp_path)

    assert reason is None
    assert total == 1
    assert entries[0]["name"] == "unused"
    assert entries[0]["file"].replace("\\", "/").endswith("index.ts")

def test_knip_timeout_is_a_refusal_not_a_clean_result(tmp_path):
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            side_effect=subprocess.TimeoutExpired("npx", 120),
        ),
    ):
        _entries, _total, reason = exports_mod.detect_dead_exports_result(tmp_path)

    assert reason is not None
    assert "timed out" in reason
    assert "knip could not run" in reason

def test_knip_that_cannot_execute_is_a_refusal_not_a_clean_result(tmp_path):
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            side_effect=FileNotFoundError("npx"),
        ),
    ):
        _entries, _total, reason = exports_mod.detect_dead_exports_result(tmp_path)

    assert reason is not None
    assert "npx" in reason

def test_cmd_exports_clean_knip_run_exits_zero(tmp_path, capsys):
    """knip ran and reported no dead exports: exit 0 with the clean message."""
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(stdout='{"issues": []}', returncode=0)
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    assert "No dead exports found" in capsys.readouterr().out


def test_cmd_exports_refuses_when_knip_could_not_run_despite_a_report(tmp_path):
    """knip writes its JSON *before* setting exit 2 ("could not run").

    An empty issues list arriving with that code is the output of a run that
    failed, so reading it as "No dead exports found." reports a tree nobody
    analyzed as clean.
    """
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(
        stdout=json.dumps({"issues": []}),
        stderr="Error: Could not load plugin esbuild\n",
        returncode=2,
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
        pytest.raises(CommandError) as excinfo,
    ):
        exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "exited with code 2" in excinfo.value.message
    assert "Could not load plugin esbuild" in excinfo.value.message
    assert "No dead exports found" not in excinfo.value.message


def test_cmd_exports_accepts_exit_code_one_as_a_completed_run(tmp_path, capsys):
    """Exit 1 means knip *found* dead exports; that is a report, not a failure."""
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(
        stdout=json.dumps(
            {
                "issues": [
                    {
                        "file": "index.ts",
                        "exports": [{"name": "unused", "line": 3, "col": 0}],
                    }
                ]
            }
        ),
        returncode=1,
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
        patch.object(exports_mod, "rel", side_effect=lambda p: p),
    ):
        exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    assert "Dead exports: 1" in capsys.readouterr().out


def test_flat_symbol_line_is_read_instead_of_the_character_offset(tmp_path):
    """``pos`` is a character offset; the line is the flat ``line`` field."""
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(
        stdout=json.dumps(
            {
                "issues": [
                    {
                        "file": "index.ts",
                        "exports": [{"name": "dead", "line": 7, "col": 3, "pos": 42}],
                    }
                ]
            }
        ),
        returncode=1,
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.get_project_root",
            return_value=tmp_path,
        ),
    ):
        entries, _total, reason = exports_mod.detect_dead_exports_result(tmp_path)

    assert reason is None
    assert [entry["line"] for entry in entries] == [7]


def test_tolerant_scan_path_warns_when_exports_were_never_checked(tmp_path, capsys):
    """``scan`` keeps going, but must not log a measured zero."""
    with patch(
        "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
        return_value=None,
    ):
        entries, total = exports_mod.detect_dead_exports(tmp_path)

    assert (entries, total) == ([], 0)
    err = capsys.readouterr().err
    assert "Dead export detection skipped" in err
    assert "npx" in err


def test_tolerant_scan_path_is_silent_on_a_clean_run(tmp_path, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("export const a = 1;\n")
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()
    completed = SimpleNamespace(stdout=json.dumps({"issues": []}), returncode=0)
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        assert exports_mod.detect_dead_exports(tmp_path) == ([], 1)

    assert "WARNING" not in capsys.readouterr().err


def test_phase_exports_clean_run_is_zone_scoped_and_findings_independent(
    tmp_path, set_project_root, monkeypatch
):
    """Phase potential uses measured, zone-scoped files on clean and dirty runs."""
    from amussis.base.discovery.file_paths import rel_to_project
    from amussis.engine.contracts.zones import FileZoneMap
    from amussis.languages.framework import make_lang_run
    from amussis.languages.typescript import TypeScriptConfig, phases_basic
    from amussis.languages.typescript._zones import TS_ZONE_RULES
    from amussis.languages.typescript.detectors.io import list_typescript_sources

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("export const a = 1;\n")
    (tmp_path / "src" / "a.test.ts").write_text("const b = 2;\n")
    lang = make_lang_run(TypeScriptConfig())
    lang.zone_map = FileZoneMap(
        list_typescript_sources(tmp_path), TS_ZONE_RULES, rel_fn=rel_to_project
    )
    monkeypatch.setattr(
        exports_mod,
        "detect_with_knip_result",
        lambda _path: ([], KnipRunStatus("ok")),
    )
    issues, potentials = phases_basic.phase_exports(tmp_path, lang)
    assert issues == []
    assert potentials == {"exports": 1}
    assert "exports" not in lang.detector_coverage

    monkeypatch.setattr(
        exports_mod,
        "detect_with_knip_result",
        lambda _path: (
            [{"file": "src/a.ts", "name": "dead", "line": 1, "kind": "export"}],
            KnipRunStatus("ok"),
        ),
    )
    issues, potentials = phases_basic.phase_exports(tmp_path, lang)
    assert len(issues) == 1
    assert potentials == {"exports": 1}


def _knip_project(tmp_path):
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "knip").touch()


def test_untrusted_knip_refused_before_spawn_with_coverage(tmp_path):
    """Denied knip: no spawn, reduced-coverage record, never silent-clean."""
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages.typescript.detectors.knip_adapter import _run_knip

    _knip_project(tmp_path)
    runtime = RuntimeContext(
        project_root=tmp_path,
        untrusted_project=True,
        allowed_tool_capabilities=frozenset({"reads_project_config"}),
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
        ) as run_mock,
        runtime_scope(runtime),
    ):
        data, status, _root = _run_knip(tmp_path)

    assert data is None
    run_mock.assert_not_called()
    assert status.state == "refused"
    assert "--allow-tool-execution executes_project_tool" in status.detail
    coverage = status.coverage()
    assert coverage is not None
    assert coverage.status == "reduced"
    assert coverage.reason == "tool_execution_refused"
    assert "--allow-tool-execution executes_project_tool" in coverage.remediation


def test_untrusted_knip_partial_allow_still_refuses_cmd_exports(tmp_path):
    """Only one of the two required capabilities does not unlock knip."""
    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    _knip_project(tmp_path)
    runtime = RuntimeContext(
        project_root=tmp_path,
        untrusted_project=True,
        allowed_tool_capabilities=frozenset({"executes_project_tool"}),
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
        ) as run_mock,
        runtime_scope(runtime),
        pytest.raises(CommandError) as excinfo,
    ):
        exports_mod.cmd_exports(_make_args(path=str(tmp_path)))

    run_mock.assert_not_called()
    assert "--allow-tool-execution reads_project_config" in excinfo.value.message


def test_knip_spawn_uses_no_install_not_yes(tmp_path):
    """The spawn never auto-confirms a registry download of knip."""
    from amussis.languages.typescript.detectors.knip_adapter import _run_knip

    _knip_project(tmp_path)
    captured: dict[str, object] = {}

    def _fake_run(cmd, **kwargs):
        captured["argv"] = cmd
        return SimpleNamespace(stdout='{"issues": []}', returncode=0, stderr="")

    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            side_effect=_fake_run,
        ),
    ):
        _data, status, _root = _run_knip(tmp_path)

    assert status.state == "ok"
    argv = captured["argv"]
    assert "--no-install" in argv
    assert "--yes" not in argv


def test_knip_missing_binary_is_install_remedy_not_generic_error(tmp_path):
    """npx --no-install missing binary => missing_tool + install remedy."""
    from amussis.languages.typescript.detectors.knip_adapter import _run_knip

    _knip_project(tmp_path)
    completed = SimpleNamespace(
        stdout="",
        returncode=1,
        stderr="npm error could not determine executable to run",
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        data, status, _root = _run_knip(tmp_path)

    assert data is None
    assert status.state == "missing_tool"
    assert "exit code 1" in status.detail
    coverage = status.coverage()
    assert coverage is not None
    assert coverage.reason == "missing_dependency"
    assert "npm install --save-dev knip" in coverage.remediation


def test_knip_other_failure_is_error_not_missing_tool(tmp_path):
    """An installable-but-failed knip spawn keeps the generic error kind."""
    from amussis.languages.typescript.detectors.knip_adapter import _run_knip

    _knip_project(tmp_path)
    completed = SimpleNamespace(
        stdout="{}", returncode=2, stderr="knip crashed while loading config"
    )
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        data, status, _root = _run_knip(tmp_path)

    assert data is None
    assert status.state == "error"
    assert status.coverage() is not None
    assert status.coverage().reason == "execution_error"


def test_knip_empty_output_without_missing_marker_stays_empty_output(tmp_path):
    from amussis.languages.typescript.detectors.knip_adapter import _run_knip

    _knip_project(tmp_path)
    completed = SimpleNamespace(stdout="", returncode=0, stderr="")
    with (
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.resolve_tool_path",
            return_value="/usr/bin/npx",
        ),
        patch(
            "amussis.languages.typescript.detectors.knip_adapter.run_bounded",
            return_value=completed,
        ),
    ):
        _data, status, _root = _run_knip(tmp_path)

    assert status.state == "empty_output"
