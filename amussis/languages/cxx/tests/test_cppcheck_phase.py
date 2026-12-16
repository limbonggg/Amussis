from __future__ import annotations

import shlex
import time
from types import SimpleNamespace

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages.cxx import phases as cxx_phases


@pytest.fixture(autouse=True)
def _argv_route_uses_result_fake(monkeypatch):
    """Route the Windows argv seam through the module's result seam."""

    def _fake_argv(tool, args, path, parser, **kwargs):
        return cxx_phases.run_tool_result(
            shlex.join([tool, *args]), path, parser, **kwargs
        )

    monkeypatch.setattr(cxx_phases, "run_tool_argv", _fake_argv, raising=True)


def test_phase_cppcheck_retries_per_file_after_batch_timeout(tmp_path, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        cxx_phases,
        "find_cxx_files",
        lambda _path: ["src/unsafe_a.cpp", "src/unsafe_b.cpp"],
        raising=True,
    )

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        assert path == tmp_path
        assert cmd.startswith("cppcheck ")
        calls.append(cmd)
        if "unsafe_a.cpp" in cmd and "unsafe_b.cpp" in cmd:
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_timeout",
                message="timeout",
                returncode=1,
            )
        if "unsafe_a.cpp" in cmd:
            return ToolRunResult(
                entries=[
                    {
                        "file": "src/unsafe_a.cpp",
                        "line": 8,
                        "message": "Using 'system' can be unsafe",
                    }
                ],
                status="ok",
                returncode=1,
            )
        if "unsafe_b.cpp" in cmd:
            return ToolRunResult(entries=[], status="empty", returncode=0)
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(
        cxx_phases,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    assert len(calls) == 3
    assert len(issues) == 1
    assert issues[0]["detector"] == "cppcheck_issue"
    assert issues[0]["summary"] == "Using 'system' can be unsafe"
    assert signals == {"cppcheck_issue": 2}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def test_phase_cppcheck_clean_run_publishes_file_denominator(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cxx_phases,
        "find_cxx_files",
        lambda _path: ["src/a.cpp", "src/b.hpp"],
        raising=True,
    )

    def _fake_run_tool_result(_cmd, _path, _parser, **_kwargs):
        return ToolRunResult(entries=[], status="empty", returncode=0)

    monkeypatch.setattr(
        cxx_phases, "run_tool_result", _fake_run_tool_result, raising=True
    )

    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    assert issues == []
    assert signals == {"cppcheck_issue": 2}


def test_phase_cppcheck_records_reduced_coverage_when_single_file_retry_still_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cxx_phases,
        "find_cxx_files",
        lambda _path: ["src/unsafe_a.cpp", "src/unsafe_b.cpp"],
        raising=True,
    )

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        if "unsafe_a.cpp" in cmd and "unsafe_b.cpp" in cmd:
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_timeout",
                message="timeout",
                returncode=1,
            )
        if "unsafe_a.cpp" in cmd:
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_timeout",
                message="timeout",
                returncode=1,
            )
        if "unsafe_b.cpp" in cmd:
            return ToolRunResult(entries=[], status="empty", returncode=0)
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(
        cxx_phases,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    assert issues == []
    assert signals == {}
    assert lang.detector_coverage["cppcheck_issue"]["status"] == "reduced"
    assert lang.detector_coverage["cppcheck_issue"]["reason"] == "tool_timeout"
    assert lang.coverage_warnings[0]["detector"] == "cppcheck_issue"

def test_phase_cppcheck_uses_unique_issue_ids_for_same_line(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cxx_phases,
        "find_cxx_files",
        lambda _path: ["src/unsafe.cpp"],
        raising=True,
    )

    def _fake_run_tool_result(_cmd, _path, _parser, **_kwargs):
        return ToolRunResult(
            entries=[
                {
                    "file": "src/unsafe.cpp",
                    "line": 8,
                    "message": "Using 'system' can be unsafe",
                },
                {
                    "file": "src/unsafe.cpp",
                    "line": 8,
                    "message": "Buffer overflow risk",
                },
            ],
            status="ok",
            returncode=1,
        )

    monkeypatch.setattr(
        cxx_phases,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    assert len(issues) == 2
    assert issues[0]["id"] != issues[1]["id"]
    # The denominator is the scanned-file count, not the finding count.
    assert signals == {"cppcheck_issue": 1}


def test_cppcheck_issue_registered_in_static_catalog():
    from amussis.base.registry import _DISPLAY_ORDER, DETECTORS
    from amussis.engine._scoring.policy.core import (
        DETECTOR_SCORING_POLICIES,
        DIMENSIONS,
    )

    meta = DETECTORS["cppcheck_issue"]
    assert meta.dimension == "Code quality"
    assert meta.tier == 2
    assert meta.file_based is False
    assert "cppcheck_issue" in _DISPLAY_ORDER

    policy = DETECTOR_SCORING_POLICIES["cppcheck_issue"]
    assert policy.dimension == "Code quality"
    assert policy.tier == 2
    assert policy.file_based is False
    dimension = next(dim for dim in DIMENSIONS if dim.name == "Code quality")
    assert "cppcheck_issue" in dimension.detectors


def test_information_records_are_classified_non_actionable():
    assert cxx_phases._is_information_record(
        {"file": "src/a.cpp", "line": 1,
         "message": "information: Include file: \"hashmap.hpp\" not found."}
    )
    assert cxx_phases._is_information_record(
        {"file": "src/a.cpp", "line": 1,
         "message": "information: Active checkers: 173/186"}
    )
    assert not cxx_phases._is_information_record(
        {"file": "src/a.cpp", "line": 1, "message": "error: uninitialized variable"}
    )


def test_compile_db_include_dirs_harvests_matching_entries(tmp_path):
    import json

    db = tmp_path / "compile_commands.json"
    db.write_text(json.dumps([
        {"file": "/repo/src/a.cpp",
         "command": "c++ -I/repo/include -I /opt/vendor/utils -c src/a.cpp"},
        {"file": "/repo/src/b.cpp",
         "arguments": ["c++", "-I/repo/other", "-c", "src/b.cpp"]},
    ]))
    dirs = cxx_phases._compile_db_include_dirs(
        tmp_path, ["src/a.cpp", "src/b.cpp", "include/h.hpp"])
    assert dirs == ["/opt/vendor/utils", "/repo/include", "/repo/other"]


def test_compile_db_include_dirs_missing_or_broken_db(tmp_path):
    assert cxx_phases._compile_db_include_dirs(tmp_path, ["src/a.cpp"]) == []
    (tmp_path / "compile_commands.json").write_text("{not json")
    assert cxx_phases._compile_db_include_dirs(tmp_path, ["src/a.cpp"]) == []


def test_phase_cppcheck_scan_deadline_exhausted_skips_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cxx_phases,
        "find_cxx_files",
        lambda _path: ["src/a.cpp", "src/b.cpp"],
        raising=True,
    )
    calls: list[str] = []

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        calls.append(cmd)
        return ToolRunResult(entries=[], status="empty", returncode=0)

    monkeypatch.setattr(
        cxx_phases, "run_tool_result", _fake_run_tool_result, raising=True
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    runtime = RuntimeContext(
        project_root=tmp_path,
        child_process_deadline=time.monotonic() - 1,
    )
    with runtime_scope(runtime):
        issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    assert calls == []
    assert issues == []
    assert signals == {}
    assert lang.detector_coverage["cppcheck_issue"]["status"] == "reduced"
    assert lang.detector_coverage["cppcheck_issue"]["reason"] == "tool_timeout"


def test_phase_cppcheck_drops_unconfirmed_unused_when_deadline_flips(tmp_path, monkeypatch):
    monkeypatch.setattr(
        cxx_phases, "find_cxx_files", lambda _path: ["src/a.cpp"], raising=True
    )
    runtime = RuntimeContext(project_root=tmp_path)
    calls: list[str] = []

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        calls.append(cmd)
        runtime.child_process_deadline = time.monotonic() - 1
        return ToolRunResult(
            entries=[
                {
                    "file": "src/a.cpp",
                    "line": 3,
                    "message": "error: unusedFunction: 'helper' is never used",
                }
            ],
            status="ok",
            returncode=0,
        )

    monkeypatch.setattr(
        cxx_phases, "run_tool_result", _fake_run_tool_result, raising=True
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    with runtime_scope(runtime):
        issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    # Whole-program confirmation was skipped (deadline), so the
    # provisional per-file unusedFunction entry must not be emitted.
    assert len(calls) == 1
    assert issues == []
    assert signals == {}
    assert lang.detector_coverage["cppcheck_issue"]["reason"] == "tool_timeout"


def test_phase_cppcheck_stops_before_later_batches_after_deadline(tmp_path, monkeypatch):
    files = [f"src/file_{index}.cpp" for index in range(30)]
    monkeypatch.setattr(
        cxx_phases, "find_cxx_files", lambda _path: files, raising=True
    )
    runtime = RuntimeContext(project_root=tmp_path)
    calls: list[str] = []

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        calls.append(cmd)
        runtime.child_process_deadline = time.monotonic() - 1
        return ToolRunResult(entries=[], status="empty", returncode=0)

    monkeypatch.setattr(
        cxx_phases, "run_tool_result", _fake_run_tool_result, raising=True
    )
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    with runtime_scope(runtime):
        issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    assert len(calls) == 1
    assert issues == []
    assert signals == {}
    assert lang.detector_coverage["cppcheck_issue"]["reason"] == "tool_timeout"
