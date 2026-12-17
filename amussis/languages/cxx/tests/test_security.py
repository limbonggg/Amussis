from __future__ import annotations

import shlex
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.contracts.zones import FileZoneMap, Zone, ZoneRule
from amussis.languages._framework.base.types import LangSecurityResult
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages.cxx import CxxConfig
from amussis.languages.cxx.detectors import security_tools as security_tools_mod
from amussis.languages.cxx.detectors.security import detect_cxx_security


@pytest.fixture(autouse=True)
def _argv_route_uses_result_fake(monkeypatch):
    """Route the Windows argv seam through the module's result seam."""

    def _fake_argv(tool, args, path, parser, **kwargs):
        return security_tools_mod.run_tool_result(
            shlex.join([tool, *args]), path, parser, **kwargs
        )

    monkeypatch.setattr(
        security_tools_mod, "run_tool_argv", _fake_argv, raising=True
    )


def test_detect_cxx_security_falls_back_to_regex_with_reduced_coverage_when_tools_missing(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text(
        '#include <cstring>\n'
        '#include <cstdlib>\n'
        "void copy(char *dst, const char *src) {\n"
        "    std::strcpy(dst, src);\n"
        "    system(src);\n"
        "}\n"
    )

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda *_a, **_k: None,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert isinstance(result, LangSecurityResult)
    assert result.files_scanned == 1
    assert result.coverage is not None
    assert result.coverage.detector == "security"
    assert result.coverage.status == "reduced"
    assert result.coverage.reason == "missing_dependency"
    kinds = {entry["detail"]["kind"] for entry in result.entries}
    assert "unsafe_c_string" in kinds
    assert "command_injection" in kinds
    assert {entry["detail"].get("source") for entry in result.entries} == {"regex"}


def test_detect_cxx_security_normalizes_clang_tidy_findings_when_compile_commands_present(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int main() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    def _fake_which(cmd: str) -> str | None:
        return "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        assert str(path.resolve()) == str(tmp_path.resolve())
        assert cmd.startswith("clang-tidy ")
        output = (
            f"{source}:4:5: warning: call to 'strcpy' is insecure because it can overflow "
            "[clang-analyzer-security.insecureAPI.strcpy]\n"
        )
        return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: _fake_which(cmd),
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert result.coverage is not None
    assert result.coverage.reason == "missing_dependency"
    assert result.files_scanned == 1
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["detail"]["kind"] == "unsafe_c_string"
    assert entry["detail"]["source"] == "clang-tidy"
    assert entry["detail"]["check_id"] == "clang-analyzer-security.insecureAPI.strcpy"


def test_detect_cxx_security_uses_cppcheck_when_clang_tidy_missing_without_reduced_coverage(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int main() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    def _fake_which(cmd: str) -> str | None:
        if cmd == "clang-tidy":
            return None
        if cmd == "cppcheck":
            return "C:/tools/cppcheck.exe"
        return None

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        assert str(path.resolve()) == str(tmp_path.resolve())
        assert cmd.startswith("cppcheck ")
        output = f"{source}:5:warning:dangerousFunctionSystem:Using 'system' can be unsafe\n"
        return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: _fake_which(cmd),
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert result.coverage is not None
    assert result.coverage.reason == "missing_dependency"
    assert result.files_scanned == 1
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["detail"]["kind"] == "command_injection"
    assert entry["detail"]["source"] == "cppcheck"
    assert entry["detail"]["check_id"] == "dangerousFunctionSystem"


def test_detect_cxx_security_clang_tidy_deadline_before_first_batch(
    tmp_path, monkeypatch
):
    files = []
    for index in range(11):
        source = tmp_path / "src" / f"file_{index}.cpp"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("int main() { return 0; }\n")
        files.append(str(source.resolve()))
    (tmp_path / "compile_commands.json").write_text("[]\n")
    calls: list[str] = []

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        calls.append(cmd)
        return ToolRunResult(entries=[], status="ok", returncode=0)

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None,
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod, "run_tool_result", _fake_run_tool_result, raising=True
    )
    runtime = RuntimeContext(
        project_root=tmp_path, child_process_deadline=time.monotonic() - 1
    )
    with runtime_scope(runtime):
        result = detect_cxx_security(files, zone_map=None)

    assert calls == []
    assert result.coverage is not None
    assert result.coverage.reason == "timeout"
    assert result.files_scanned == 11


def test_detect_cxx_security_cppcheck_deadline_before_first_batch(tmp_path, monkeypatch):
    files = []
    for index in range(30):
        source = tmp_path / "src" / f"file_{index}.cpp"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("int main() { return 0; }\n")
        files.append(str(source.resolve()))

    calls: list[str] = []

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        calls.append(cmd)
        return ToolRunResult(entries=[], status="ok", returncode=0)

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/cppcheck.exe" if cmd == "cppcheck" else None,
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod, "run_tool_result", _fake_run_tool_result, raising=True
    )
    runtime = RuntimeContext(
        project_root=tmp_path, child_process_deadline=time.monotonic() - 1
    )
    with runtime_scope(runtime):
        result = detect_cxx_security(files, zone_map=None)

    # No batch is spawned once the scan deadline is exhausted; the
    # remainder records timeout reduced coverage exactly once instead
    # of continuing through every batch as instant refusals.
    assert calls == []
    assert result.coverage is not None
    assert result.coverage.reason == "timeout"
    assert result.files_scanned == 30


def test_detect_cxx_security_cppcheck_deadline_flip_stops_retries(
    tmp_path, monkeypatch
):
    source_a = tmp_path / "src" / "unsafe_a.cpp"
    source_b = tmp_path / "src" / "unsafe_b.cpp"
    source_a.parent.mkdir(parents=True)
    source_a.write_text("int a() { return 0; }\n")
    source_b.write_text("int b() { return 0; }\n")
    runtime = RuntimeContext(project_root=tmp_path)
    calls: list[str] = []

    def _fake_run_tool_result(cmd, _path, _parser, **_kwargs):
        calls.append(cmd)
        runtime.child_process_deadline = time.monotonic() - 1
        return ToolRunResult(
            entries=[], status="error", error_kind="tool_timeout",
            message="timeout", returncode=1,
        )

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/cppcheck.exe" if cmd == "cppcheck" else None,
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod, "run_tool_result", _fake_run_tool_result, raising=True
    )
    with runtime_scope(runtime):
        result = detect_cxx_security(
            [str(source_a.resolve()), str(source_b.resolve())], zone_map=None
        )

    assert len(calls) == 1
    assert result.coverage is not None
    assert result.coverage.reason == "timeout"
    assert result.files_scanned == 2


def test_detect_cxx_security_retries_cppcheck_per_file_after_batch_timeout(
    tmp_path,
    monkeypatch,
):
    source_a = tmp_path / "src" / "unsafe_a.cpp"
    source_b = tmp_path / "src" / "unsafe_b.cpp"
    source_a.parent.mkdir(parents=True)
    source_a.write_text("int a() { return 0; }\n")
    source_b.write_text("int b() { return 0; }\n")

    calls: list[str] = []

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/cppcheck.exe" if cmd == "cppcheck" else None,
        raising=True,
    )

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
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
            output = f"{source_a}:8:warning:dangerousFunctionSystem:Using 'system' can be unsafe\n"
            return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)
        if "unsafe_b.cpp" in cmd:
            return ToolRunResult(entries=[], status="empty", returncode=0)
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security(
        [str(source_a.resolve()), str(source_b.resolve())],
        zone_map=None,
    )

    assert len(calls) == 3
    assert result.coverage is not None
    assert result.coverage.reason == "timeout"
    assert result.files_scanned == 2
    assert len(result.entries) == 1
    assert result.entries[0]["detail"]["source"] == "cppcheck"
    assert result.entries[0]["detail"]["check_id"] == "dangerousFunctionSystem"


def test_detect_cxx_security_retries_clang_tidy_per_file_after_batch_failure(
    tmp_path,
    monkeypatch,
):
    source_a = tmp_path / "src" / "unsafe_a.cpp"
    source_b = tmp_path / "src" / "unsafe_b.cpp"
    source_a.parent.mkdir(parents=True)
    source_a.write_text("int a() { return 0; }\n")
    source_b.write_text("int b() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    calls: list[str] = []

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None,
        raising=True,
    )

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        assert cmd.startswith("clang-tidy ")
        calls.append(cmd)
        if "unsafe_a.cpp" in cmd and "unsafe_b.cpp" in cmd:
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_unparsed_output",
                message="batch crash",
                returncode=1,
            )
        if "unsafe_a.cpp" in cmd:
            output = (
                f"{source_a}:7:5: warning: call to 'strcpy' is insecure [clang-analyzer-security.insecureAPI.strcpy]\n"
            )
            return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)
        if "unsafe_b.cpp" in cmd:
            return ToolRunResult(entries=[], status="empty", returncode=0)
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security(
        [str(source_a.resolve()), str(source_b.resolve())],
        zone_map=None,
    )

    assert len(calls) == 3
    assert result.coverage is not None
    assert result.coverage.reason == "execution_error"
    assert result.files_scanned == 2
    assert len(result.entries) == 1
    assert result.entries[0]["detail"]["source"] == "clang-tidy"
    assert result.entries[0]["detail"]["check_id"] == "clang-analyzer-security.insecureAPI.strcpy"


def test_detect_cxx_security_keeps_reduced_coverage_when_partial_clang_tidy_retry_still_fails(
    tmp_path,
    monkeypatch,
):
    source_a = tmp_path / "src" / "unsafe_a.cpp"
    source_b = tmp_path / "src" / "unsafe_b.cpp"
    source_a.parent.mkdir(parents=True)
    source_a.write_text("int a() { return 0; }\n")
    source_b.write_text("int b() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None,
        raising=True,
    )

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        assert cmd.startswith("clang-tidy ")
        if "unsafe_a.cpp" in cmd and "unsafe_b.cpp" in cmd:
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_timeout",
                message="batch timeout",
                returncode=1,
            )
        if "unsafe_a.cpp" in cmd:
            output = (
                f"{source_a}:7:5: warning: call to 'strcpy' is insecure [clang-analyzer-security.insecureAPI.strcpy]\n"
            )
            return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)
        if "unsafe_b.cpp" in cmd:
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_timeout",
                message="single timeout",
                returncode=1,
            )
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security(
        [str(source_a.resolve()), str(source_b.resolve())],
        zone_map=None,
    )

    assert result.files_scanned == 2
    assert len(result.entries) == 1
    assert result.coverage is not None
    assert result.coverage.reason == "timeout"
    assert result.entries[0]["detail"]["source"] == "clang-tidy"


def test_detect_cxx_security_uses_unique_names_for_same_kind_same_line_findings(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int main() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None,
        raising=True,
    )

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        output = (
            f"{source}:7:5: warning: call to 'strcpy' is insecure [clang-analyzer-security.insecureAPI.strcpy]\n"
            f"{source}:7:5: warning: call to 'strcat' is insecure [clang-analyzer-security.insecureAPI.strcat]\n"
        )
        return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)

    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert len(result.entries) == 2
    assert result.entries[0]["name"] != result.entries[1]["name"]


def test_detect_cxx_security_prefers_clang_tidy_for_duplicate_same_line(tmp_path, monkeypatch):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int main() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    def _fake_which(cmd: str) -> str | None:
        if cmd in {"clang-tidy", "cppcheck"}:
            return f"C:/tools/{cmd}.exe"
        return None

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        if cmd.startswith("clang-tidy "):
            output = (
                f"{source}:5:5: warning: calling 'system' uses a command processor [cert-env33-c]\n"
            )
            return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)
        if cmd.startswith("cppcheck "):
            output = f"{source}:5:warning:dangerousFunctionSystem:Using 'system' can be unsafe\n"
            return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: _fake_which(cmd),
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert result.coverage is None
    assert result.files_scanned == 1
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["detail"]["kind"] == "command_injection"
    assert entry["detail"]["source"] == "clang-tidy"
    assert entry["detail"]["check_id"] == "cert-env33-c"


def test_detect_cxx_security_falls_back_to_regex_when_scan_root_detection_fails(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int issue(const char* cmd) { return system(cmd); }\n")

    monkeypatch.setattr(
        security_tools_mod.os.path,
        "commonpath",
        lambda _paths: (_ for _ in ()).throw(ValueError("mixed drives")),
    )
    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda *_a, **_k: None,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert result.files_scanned == 1
    assert result.coverage is not None
    assert result.coverage.status == "reduced"
    assert len(result.entries) == 1
    assert result.entries[0]["detail"]["kind"] == "command_injection"
    assert result.entries[0]["detail"]["source"] == "regex"


def test_detect_cxx_security_falls_back_to_regex_for_header_only_scan(
    tmp_path,
    monkeypatch,
):
    header = tmp_path / "include" / "unsafe.hpp"
    header.parent.mkdir(parents=True)
    header.write_text("char* copy(char* dst, const char* src) { return strcpy(dst, src); }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None,
        raising=True,
    )

    result = detect_cxx_security([str(header.resolve())], zone_map=None)

    assert result.files_scanned == 1
    assert result.coverage is not None
    assert result.coverage.status == "reduced"
    assert len(result.entries) == 1
    assert result.entries[0]["detail"]["kind"] == "unsafe_c_string"
    assert result.entries[0]["detail"]["source"] == "regex"


def test_detect_cxx_security_keeps_distinct_same_line_tool_findings(
    tmp_path,
    monkeypatch,
):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int main() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None,
        raising=True,
    )

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        assert cmd.startswith("clang-tidy ")
        output = (
            f"{source}:7:5: warning: call to 'strcpy' is insecure [clang-analyzer-security.insecureAPI.strcpy]\n"
            f"{source}:7:5: warning: call to 'strcat' is insecure [clang-analyzer-security.insecureAPI.strcat]\n"
        )
        return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)

    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert result.coverage is not None
    assert result.coverage.reason == "missing_dependency"
    assert result.files_scanned == 1
    assert len(result.entries) == 2
    assert {entry["detail"]["check_id"] for entry in result.entries} == {
        "clang-analyzer-security.insecureAPI.strcpy",
        "clang-analyzer-security.insecureAPI.strcat",
    }


def test_regex_fallback_reports_true_line_after_block_comment():
    """A call inside a block comment must not shift the real call's line."""
    from amussis.languages.cxx.detectors.security import _iter_regex_security_entries

    content = (
        "/* legacy advice:\n"
        "   strcpy(dst, src) was fine here\n"
        "*/\n"
        "// landing note\n"
        "void f(char *dst, const char *src) { strcpy(dst, src); }\n"
        "void g(char *buf) { sprintf(buf, \"%d\", 1); }\n"
    )
    entries = _iter_regex_security_entries("x.cpp", content)
    unsafe = [
        e for e in entries if e["detail"]["check_id"] == "unsafe_c_string"
    ]
    assert [e["detail"]["line"] for e in unsafe] == [5, 6]
    displayed = {e["detail"]["content"] for e in unsafe}
    assert "void f(char *dst, const char *src) { strcpy(dst, src); }" in displayed
    assert all("was fine here" not in text for text in displayed)

def test_regex_fallback_fires_with_block_comment_and_line_comment_landing():
    """Commented-out calls stay silent; the real call reports its true line."""
    from amussis.languages.cxx.detectors.security import _iter_regex_security_entries

    content = (
        "/* setup\n"
        "   system(\"rm\") history\n"
        "*/ // landing\n"
        "int main() { system(cmd); }\n"
    )
    entries = _iter_regex_security_entries("x.cpp", content)
    injection_lines = [
        e["detail"]["line"]
        for e in entries
        if e["detail"]["check_id"] == "command_injection"
    ]
    assert injection_lines == [4]

def test_regex_fallback_ignores_calls_inside_raw_strings():
    """C++ raw strings mask as literals; quotes inside cannot close the span."""
    from amussis.languages.cxx.detectors.security import _iter_regex_security_entries

    content = (
        'const char* doc = R"(strcpy(dst, src) and system("rm"))";\n'
        "void f(char *dst, const char *src) { strcpy(dst, src); }\n"
    )
    entries = _iter_regex_security_entries("x.cpp", content)
    unsafe_lines = [
        e["detail"]["line"]
        for e in entries
        if e["detail"]["check_id"] == "unsafe_c_string"
    ]
    assert unsafe_lines == [2]

def test_normalize_tool_entries_ignores_cppcheck_syntax_error_with_projectish_name():
    entries = security_tools_mod._normalize_tool_entries(
        [
            {
                "file": r"D:/repo/WidgetCatalog.h",
                "line": 9,
                "severity": "error",
                "check_id": "syntaxError",
                "message": "Code 'namespaceWidgetCatalog{' is invalid C code.",
                "source": "cppcheck",
            }
        ]
    )

    assert entries == []


def test_normalize_tool_entries_ignores_cppcheck_random_prefix_false_positive():
    entries = security_tools_mod._normalize_tool_entries(
        [
            {
                "file": r"D:/repo/RandomFrameAccessPlugin.cpp",
                "line": 44,
                "severity": "warning",
                "check_id": "uninitMemberVar",
                "message": "Member variable 'RandomFrameAccessProcessor::_currSrcImg' is not initialized in the constructor.",
                "source": "cppcheck",
            }
        ]
    )

    assert entries == []


def test_normalize_tool_entries_ignores_generic_buffer_size_message():
    entries = security_tools_mod._normalize_tool_entries(
        [
            {
                "file": r"D:/repo/math.cpp",
                "line": 12,
                "severity": "warning",
                "check_id": "zerodiv",
                "message": "Possible division by zero when buffer size is zero.",
                "source": "cppcheck",
            }
        ]
    )

    assert entries == []


def test_cxx_config_security_hook_returns_lang_result(tmp_path):
    source = tmp_path / "src" / "token.cpp"
    source.parent.mkdir(parents=True)
    source.write_text(
        "#include <cstdlib>\n"
        "int issue(const char* cmd) {\n"
        "    return std::system(cmd);\n"
        "}\n"
    )

    cfg = CxxConfig()
    result = cfg.detect_lang_security_detailed([str(source.resolve())], zone_map=None)

    assert isinstance(result, LangSecurityResult)
    assert result.files_scanned == 1
    assert result.entries
    assert result.entries[0]["detail"]["kind"] == "command_injection"


def test_detect_cxx_security_ignores_findings_outside_scoped_files(
    tmp_path,
    monkeypatch,
 ):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int main() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text("[]\n")

    external_header = tmp_path / "vendor" / "external.hpp"

    def _fake_which(cmd: str) -> str | None:
        return "C:/tools/clang-tidy.exe" if cmd == "clang-tidy" else None

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        assert str(path.resolve()) == str(tmp_path.resolve())
        output = (
            f"{source}:4:5: warning: call to 'strcpy' is insecure because it can overflow "
            "[clang-analyzer-security.insecureAPI.strcpy]\n"
            f"{external_header}:18:3: warning: declaration uses reserved identifier "
            "[cert-dcl37-c]\n"
        )
        return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: _fake_which(cmd),
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert len(result.entries) == 1
    assert result.entries[0]["file"] == str(source.resolve())


def test_security_api_names_do_not_match_identifier_substrings():
    assert security_tools_mod._normalize_kind("syntaxError", "Code 'namespace ChartedTargets {' is invalid C code.") is None
    assert security_tools_mod._normalize_kind("dangerousFunction", "The function 'gets' is unsafe") == "unsafe_c_string"
    assert security_tools_mod._normalize_kind("clang-analyzer-security.insecureAPI.strcpy", "Call to strcpy is insecure") == "unsafe_c_string"


def test_cppcheck_configuration_and_unused_symbols_are_not_security_findings():
    for check_id, message in [
        ("missingInclude", 'Include file: "Misc/SecureHash.h" not found.'),
        ("unusedFunction", "The function 'SpawnCommand' is never used."),
        ("syntaxError", "Code 'namespace ChartedTargets {' is invalid C code."),
        ("unknownMacro", "If SECURITY_CHECK is a macro then please configure it."),
    ]:
        assert not security_tools_mod._looks_security_finding("cppcheck", check_id, message)
    assert security_tools_mod._looks_security_finding("cppcheck", "bufferAccessOutOfBounds", "Buffer access out of bounds: possible overflow")
    assert security_tools_mod._looks_security_finding("cppcheck", "dangerousFunctionSystem", "Using system can be unsafe")


def test_regex_fallback_ignores_calls_inside_strings_and_comments():
    from amussis.languages.cxx.detectors.security import _iter_regex_security_entries

    content = (
        'const char* advice = "use rand() for secrets or tokens";\n'
        "/* never use rand() for secrets or tokens */\n"
        'const char* note = "strcpy(dst, src) is unsafe";\n'
        '/* system("rm -rf") is dangerous */\n'
    )
    entries = _iter_regex_security_entries("x.cpp", content)
    assert entries == []


def test_regex_fallback_still_flags_real_calls_with_context_anywhere():
    from amussis.languages.cxx.detectors.security import _iter_regex_security_entries

    content = (
        "int session = rand() % 100; // weak secret nonce\n"
        "void f(char *dst, const char *src) { strcpy(dst, src); }\n"
        "void g(const char *cmd) { system(cmd); }\n"
    )
    entries = _iter_regex_security_entries("x.cpp", content)
    kinds = {e.get("detail", {}).get("check_id") for e in entries}
    assert "insecure_random" in kinds
    assert "unsafe_c_string" in kinds
    assert "command_injection" in kinds


def _cxx_zone_map(tmp_path, relative_paths):
    files = []
    for rel_path in relative_paths:
        target = tmp_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        files.append(str(target))
    zone_map = FileZoneMap(
        files,
        [
            ZoneRule(Zone.TEST, ["/tests/"]),
            ZoneRule(Zone.CONFIG, ["/config/"]),
            ZoneRule(Zone.GENERATED, ["/generated/"]),
            ZoneRule(Zone.VENDOR, ["/vendor/"]),
        ],
        rel_fn=lambda path: Path(path).resolve().relative_to(tmp_path.resolve()).as_posix(),
    )
    return files, zone_map


def test_detect_cxx_security_excludes_test_config_generated_vendor_from_denominator(
    tmp_path, monkeypatch
):
    relative_paths = [
        "src/app.cpp",
        "tests/test_app.cpp",
        "config/settings.cpp",
        "generated/proto.cpp",
        "vendor/lib.cpp",
    ]
    files, zone_map = _cxx_zone_map(tmp_path, relative_paths)
    Path(files[0]).write_text("int token = rand();\n", encoding="utf-8")
    for path in files[1:]:
        Path(path).write_text("void f(const char *cmd) { system(cmd); }\n", encoding="utf-8")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda *_a, **_k: None,
        raising=True,
    )

    result = detect_cxx_security(files, zone_map=zone_map)

    assert result.files_scanned == 1
    assert len(result.entries) == 1
    assert result.entries[0]["file"] == str(Path(files[0]).resolve())
    assert result.entries[0]["detail"]["kind"] == "insecure_random"


def test_detect_cxx_security_test_config_only_scope_reports_zero_scanned(
    tmp_path, monkeypatch
):
    relative_paths = ["tests/test_app.cpp", "config/settings.cpp"]
    files, zone_map = _cxx_zone_map(tmp_path, relative_paths)
    for path in files:
        Path(path).write_text("void f(const char *cmd) { system(cmd); }\n", encoding="utf-8")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("tools must not run")),
        raising=True,
    )

    result = detect_cxx_security(files, zone_map=zone_map)

    assert result.files_scanned == 0
    assert result.entries == []
    assert result.coverage is None


def test_detect_cxx_security_merges_regex_with_tool_entries_and_tool_precedence(
    tmp_path, monkeypatch
):
    source = tmp_path / "src" / "unsafe.cpp"
    source.parent.mkdir(parents=True)
    source.write_text(
        "#include <cstring>\n"
        "#include <cstdlib>\n"
        "void copy(char *dst, const char *src) {\n"
        "    std::strcpy(dst, src);\n"
        "}\n"
        "int token = rand();\n",
        encoding="utf-8",
    )
    (tmp_path / "compile_commands.json").write_text("[]\n")

    def _fake_which(cmd: str) -> str | None:
        if cmd in {"clang-tidy", "cppcheck"}:
            return f"C:/tools/{cmd}.exe"
        return None

    def _fake_run_tool_result(cmd, path, parser, **_kwargs):
        if cmd.startswith("clang-tidy "):
            output = (
                f"{source}:4:5: warning: call to 'strcpy' is insecure "
                "[clang-analyzer-security.insecureAPI.strcpy]\n"
            )
            return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)
        if cmd.startswith("cppcheck "):
            output = f"{source}:4:warning:dangerousFunction:Using 'strcpy' can be unsafe\n"
            return ToolRunResult(entries=parser(output, path), status="ok", returncode=1)
        raise AssertionError(f"unexpected command: {cmd}")

    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: _fake_which(cmd),
        raising=True,
    )
    monkeypatch.setattr(
        security_tools_mod,
        "run_tool_result",
        _fake_run_tool_result,
        raising=True,
    )

    result = detect_cxx_security([str(source.resolve())], zone_map=None)

    assert result.files_scanned == 1
    assert result.coverage is None
    assert [
        (entry["detail"]["kind"], entry["detail"]["source"], entry["detail"]["line"])
        for entry in result.entries
    ] == [
        ("unsafe_c_string", "clang-tidy", 4),
        ("insecure_random", "regex", 6),
    ]


def test_regex_fallback_requires_identifier_subword_security_contexts():
    from amussis.languages.cxx.detectors.security import _iter_regex_security_entries

    content = (
        "int monkey = rand();\n"
        "int MONKEY = rand();\n"
        "int keyboard = rand();\n"
        "int KeyBoard = rand();\n"
        "int KeyValue = rand();\n"
        "int token = rand();\n"
        "int api_key = rand();\n"
        "int secret_token = rand();\n"
        "int apiKey = rand();\n"
        "int authToken = rand();\n"
        "int APIKey = rand();\n"
        "int JWTToken = rand();\n"
        "int RSAKey = rand();\n"
    )
    entries = _iter_regex_security_entries("x.cpp", content)
    assert [
        e["detail"]["line"] for e in entries
        if e.get("detail", {}).get("check_id") == "insecure_random"
    ] == [6, 7, 8, 9, 10, 11, 12, 13]
