"""Shared process and payload fixtures for C# Roslyn dependency tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.languages.csharp.detectors.deps as deps_mod
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.base.tool_execution_policy import CLI, EXECUTES_PROJECT_BUILD
from amussis.languages.csharp.detectors.deps import (
    _build_dep_graph_roslyn,
    build_dep_graph,
)

UNTRUSTED_CAPABILITY_CASES = [
    frozenset(),
    frozenset({EXECUTES_PROJECT_BUILD}),
]


def roslyn_proc(payload: bytes, *, returncode: int = 0, **extra: object):
    fields: dict[str, object] = {"stderr": b""}
    fields.update(extra)
    return SimpleNamespace(returncode=returncode, stdout=payload, **fields)


def roslyn_files_payload(
    *entries: tuple[Path | str, list[Path | str]],
) -> bytes:
    files = [
        {"file": str(source), "imports": [str(target) for target in imports]}
        for source, imports in entries
    ]
    return json.dumps({"files": files}).encode("utf-8")


def write_roslyn_pair(tmp_path: Path) -> tuple[Path, Path]:
    program, service = write_heuristic_sources(tmp_path)
    return program.resolve(), service.resolve()


def write_heuristic_sources(tmp_path: Path) -> tuple[Path, Path]:
    program = tmp_path / "Program.cs"
    service = tmp_path / "Services" / "Greeter.cs"
    service.parent.mkdir(parents=True, exist_ok=True)
    program.write_text(
        "\n".join(
            [
                "using Demo.Services;",
                "namespace DemoApp;",
                "class Program { Greeter greeter; }",
            ]
        )
    )
    service.write_text("\n".join(["namespace Demo.Services;", "class Greeter {}"]))
    return program, service


def assert_import_edge(graph: dict, source: Path, target: Path) -> None:
    source_key = str(source.resolve())
    target_key = str(target.resolve())
    assert source_key in graph
    assert target_key in graph
    assert target_key in graph[source_key]["imports"]


def two_file_roslyn_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    source, target = write_roslyn_pair(tmp_path)
    payload = roslyn_files_payload((source, [target]), (target, []))
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(deps_mod, "run_bounded", lambda *a, **k: roslyn_proc(payload))
    return source, target


def capture_roslyn_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    env_cmd: str = "fake-roslyn --json",
) -> dict[str, object]:
    source = (tmp_path / "Program.cs").resolve()
    payload = roslyn_files_payload((source, []))
    captured: dict[str, object] = {}

    def _fake_run(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return roslyn_proc(payload)

    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", env_cmd)
    monkeypatch.setattr(deps_mod, "run_bounded", _fake_run)
    build_dep_graph(tmp_path)
    return captured


def assert_roslyn_runner_contract(
    captured: dict[str, object], tmp_path: Path
) -> None:
    assert captured.get("args") and "kwargs" in captured
    cmd = captured["args"][0]
    kwargs = captured["kwargs"]
    assert isinstance(cmd, list)
    assert kwargs["shell"] is False
    assert kwargs["text"] is False
    assert kwargs["timeout"] >= 1
    assert cmd[-1] == str(tmp_path)


def check_explicit_roslyn_preference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> list:
    source = (tmp_path / "Program.cs").resolve()
    payload = roslyn_files_payload((source, []))
    captured: dict[str, object] = {}

    def _fake_run(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return roslyn_proc(payload)

    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "env-roslyn --json")
    monkeypatch.setattr(deps_mod, "run_bounded", _fake_run)
    build_dep_graph(tmp_path, roslyn_cmd="explicit-roslyn --json")
    cmd = captured["args"][0]
    assert isinstance(cmd, list)
    assert cmd[0] == "explicit-roslyn"
    assert "env-roslyn" not in " ".join(cmd)
    return cmd


def install_roslyn_failure_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(
        deps_mod,
        "run_bounded",
        lambda *a, **k: roslyn_proc(b"", returncode=1, stderr=b"failed"),
    )


def check_heuristic_fallback_after_roslyn_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict, Path, Path]:
    program, service = write_heuristic_sources(tmp_path)
    install_roslyn_failure_runner(monkeypatch)
    graph = build_dep_graph(tmp_path)
    assert_import_edge(graph, program, service)
    return graph, program, service


def heuristic_fallback_with_oversize_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    output_truncated: bool,
) -> tuple[dict, Path, Path]:
    program, service = write_heuristic_sources(tmp_path)
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES", "128")

    def _oversize(*args, **kwargs):
        payload = roslyn_files_payload((service, [])) + b" " * 2048
        return roslyn_proc(payload, output_truncated=output_truncated)

    monkeypatch.setattr(deps_mod, "run_bounded", _oversize)
    return build_dep_graph(tmp_path), program, service


def check_untrusted_roslyn_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allowed: frozenset[str]
) -> tuple[object, object, list]:
    calls: list = []

    def _fake_run(*args, **kwargs):
        calls.append(args)
        return roslyn_proc(b'{"files": []}')

    monkeypatch.setattr(deps_mod, "run_bounded", _fake_run)
    runtime = RuntimeContext(
        project_root=tmp_path,
        untrusted_project=True,
        allowed_tool_capabilities=allowed,
    )
    with runtime_scope(runtime):
        graph, reason = _build_dep_graph_roslyn(tmp_path, "fake-roslyn --json")
    assert graph is None
    assert reason is None
    assert calls == []
    return graph, reason, calls


def exercise_untrusted_roslyn_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[object, list]:
    source = (tmp_path / "Program.cs").resolve()
    source.write_text("class Program {}\n")
    payload = roslyn_files_payload((source, []))
    calls: list = []

    def _fake_run(*args, **kwargs):
        calls.append(args)
        return roslyn_proc(payload)

    monkeypatch.setattr(deps_mod, "run_bounded", _fake_run)
    monkeypatch.delenv("AMUSSIS_CSHARP_ROSLYN_CMD", raising=False)
    runtime = RuntimeContext(
        project_root=tmp_path,
        untrusted_project=True,
        allowed_tool_capabilities=frozenset({CLI}),
    )
    with runtime_scope(runtime):
        graph, _reason = _build_dep_graph_roslyn(tmp_path, "fake-roslyn --json")
    return graph, calls
