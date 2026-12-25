"""Roslyn graph spawns run through the bounded byte-capture runner.

The seam is ``deps.run_bounded`` (the module where production code looks
the runner up): direct argv, no shell, the configured report budget as
``max_output_bytes``, and truncation treated as unavailable — never a
parse of the kept prefix.
"""

from __future__ import annotations

import json
import logging
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

import amussis.languages.csharp.detectors.deps as deps_mod
from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.languages.csharp.detectors.deps import (
    ROSLYN_EDGE_LIMIT_PREFIX,
    _build_dep_graph_roslyn,
    build_dep_graph,
    build_dep_graph_with_status,
)


def _proc(payload: bytes, *, returncode: int = 0, **extra: object):
    from types import SimpleNamespace

    fields: dict[str, object] = {"stderr": b""}
    fields.update(extra)
    return SimpleNamespace(returncode=returncode, stdout=payload, **fields)


def test_build_dep_graph_uses_roslyn_payload_when_available(tmp_path, monkeypatch):
    source = (tmp_path / "Program.cs").resolve()
    target = (tmp_path / "Services" / "Greeter.cs").resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "files": [
                {"file": str(source), "imports": [str(target)]},
                {"file": str(target), "imports": []},
            ]
        }
    ).encode("utf-8")

    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(deps_mod, "run_bounded", lambda *a, **k: _proc(payload))

    graph = build_dep_graph(tmp_path)

    assert str(source) in graph
    assert str(target) in graph
    assert str(target) in graph[str(source)]["imports"]


def test_build_dep_graph_roslyn_invokes_runner_without_shell(tmp_path, monkeypatch):
    source = (tmp_path / "Program.cs").resolve()
    payload = json.dumps(
        {"files": [{"file": str(source), "imports": []}]}
    ).encode("utf-8")
    captured: dict[str, object] = {}

    def _fake_run(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return _proc(payload)

    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn --json")
    monkeypatch.setattr(deps_mod, "run_bounded", _fake_run)

    build_dep_graph(tmp_path)

    cmd = captured["args"][0]
    kwargs = captured["kwargs"]
    assert isinstance(cmd, list)
    assert kwargs["shell"] is False
    assert kwargs["text"] is False
    assert kwargs["timeout"] >= 1
    assert kwargs["max_output_bytes"] >= 1
    assert kwargs["scan_root"] == tmp_path
    assert cmd[-1] == str(tmp_path)


def test_build_dep_graph_prefers_explicit_roslyn_cmd_over_env(tmp_path, monkeypatch):
    source = (tmp_path / "Program.cs").resolve()
    payload = json.dumps(
        {"files": [{"file": str(source), "imports": []}]}
    ).encode("utf-8")
    captured: dict[str, object] = {}

    def _fake_run(*args, **kwargs):
        captured["args"] = args
        return _proc(payload)

    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "env-roslyn --json")
    monkeypatch.setattr(deps_mod, "run_bounded", _fake_run)

    build_dep_graph(tmp_path, roslyn_cmd="explicit-roslyn --json")

    cmd = captured["args"][0]
    assert isinstance(cmd, list)
    assert cmd[0] == "explicit-roslyn"
    assert "env-roslyn" not in " ".join(cmd)


def _write_heuristic_sources(tmp_path: Path) -> tuple[Path, Path]:
    program = tmp_path / "Program.cs"
    service = tmp_path / "Services" / "Greeter.cs"
    service.parent.mkdir(parents=True, exist_ok=True)
    program.write_text(
        "\n".join(
            ["using Demo.Services;", "namespace DemoApp;", "class Program { Greeter greeter; }"]
        )
    )
    service.write_text(
        "\n".join(["namespace Demo.Services;", "class Greeter {}"])
    )
    return program, service


def _assert_heuristic_edge(graph, program: Path, service: Path) -> None:
    program_key = str(program.resolve())
    service_key = str(service.resolve())
    assert program_key in graph
    assert service_key in graph
    assert service_key in graph[program_key]["imports"]


def test_build_dep_graph_falls_back_when_roslyn_command_fails(tmp_path, monkeypatch):
    program, service = _write_heuristic_sources(tmp_path)
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(
        deps_mod,
        "run_bounded",
        lambda *a, **k: _proc(b"", returncode=1, stderr=b"failed"),
    )

    graph = build_dep_graph(tmp_path)

    _assert_heuristic_edge(graph, program, service)


def test_build_dep_graph_with_status_reports_roslyn_failure(tmp_path, monkeypatch):
    program, service = _write_heuristic_sources(tmp_path)
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(
        deps_mod,
        "run_bounded",
        lambda *a, **k: _proc(b"", returncode=1, stderr=b"failed"),
    )

    graph, failure = build_dep_graph_with_status(tmp_path)

    _assert_heuristic_edge(graph, program, service)
    assert failure == "the Roslyn command exited with status 1"


def test_roslyn_timeout_reports_effective_timeout_not_configured(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_TIMEOUT_SECONDS", "20")

    def _timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 2.5)

    monkeypatch.setattr(deps_mod, "run_bounded", _timeout)

    graph, reason = _build_dep_graph_roslyn(tmp_path)

    assert graph is None
    assert reason == "the Roslyn command timed out after 2.5s"


def test_roslyn_unsafe_batch_shim_is_reported_as_failure(tmp_path, monkeypatch):
    program, service = _write_heuristic_sources(tmp_path)
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")

    def _refuse(*args, **kwargs):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    monkeypatch.setattr(deps_mod, "run_bounded", _refuse)

    graph, failure = build_dep_graph_with_status(tmp_path)

    _assert_heuristic_edge(graph, program, service)
    assert failure is not None
    assert "batch shim invocation refused" in failure


def test_build_dep_graph_with_status_is_clean_when_roslyn_succeeds(
    tmp_path, monkeypatch
):
    source = (tmp_path / "Program.cs").resolve()
    target = (tmp_path / "Services" / "Greeter.cs").resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "files": [
                {"file": str(source), "imports": [str(target)]},
                {"file": str(target), "imports": []},
            ]
        }
    ).encode("utf-8")
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(deps_mod, "run_bounded", lambda *a, **k: _proc(payload))

    graph, failure = build_dep_graph_with_status(tmp_path)

    assert failure is None
    assert str(target) in graph[str(source)]["imports"]


def test_build_dep_graph_with_status_without_roslyn_is_clean(tmp_path, monkeypatch):
    _write_heuristic_sources(tmp_path)
    monkeypatch.delenv("AMUSSIS_CSHARP_ROSLYN_CMD", raising=False)

    _graph, failure = build_dep_graph_with_status(tmp_path)

    assert failure is None


def test_build_dep_graph_uses_fallback_when_roslyn_payload_truncated(
    tmp_path, monkeypatch
):
    program, service = _write_heuristic_sources(tmp_path)
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES", "128")
    monkeypatch.setattr(
        deps_mod,
        "run_bounded",
        lambda *a, **k: _proc(
            b"{" + b"x" * 2048 + b"}", output_truncated=True
        ),
    )

    graph = build_dep_graph(tmp_path)

    _assert_heuristic_edge(graph, program, service)


def _roslyn_script_cmd(tmp_path: Path, payload: bytes) -> str:
    """A real subprocess emitting *payload* verbatim as the Roslyn cmd."""
    script = tmp_path / "fake_roslyn.py"
    script.write_text(
        "import sys\n"
        f"sys.stdout.buffer.write({payload!r})\n"
        "sys.stdout.buffer.flush()\n",
        encoding="utf-8",
    )
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"


def _roslyn_json_payload(tmp_path: Path) -> tuple[Path, Path, bytes]:
    source = (tmp_path / "Program.cs").resolve()
    target = (tmp_path / "Services" / "Greeter.cs").resolve()
    payload = json.dumps(
        {"files": [{"file": str(source), "imports": [str(target)]}]}
    ).encode("utf-8")
    return source, target, payload


def test_roslyn_truncated_valid_json_prefix_is_not_parsed(tmp_path, monkeypatch):
    """Excess bytes after a complete in-budget JSON prefix still mean no graph.

    The runner keeps exactly the first ``budget`` bytes — here a whole
    valid JSON document — and flags truncation. Parsing that prefix
    would return a graph; the bounded path must fall back instead.
    """
    _source, _target, payload = _roslyn_json_payload(tmp_path)
    monkeypatch.setenv(
        "AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES", str(len(payload))
    )
    cmd = _roslyn_script_cmd(tmp_path, payload + b" " * 512)

    graph, reason = _build_dep_graph_roslyn(tmp_path, roslyn_cmd=cmd)
    assert graph is None
    assert reason


def test_roslyn_truncated_invalid_utf8_excess_is_not_parsed(tmp_path, monkeypatch):
    """Invalid-UTF8 excess bytes truncate the same way: no prefix parse."""
    _source, _target, payload = _roslyn_json_payload(tmp_path)
    monkeypatch.setenv(
        "AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES", str(len(payload))
    )
    cmd = _roslyn_script_cmd(tmp_path, payload + b"\xff\xfe" + b"x" * 512)

    graph, reason = _build_dep_graph_roslyn(tmp_path, roslyn_cmd=cmd)
    assert graph is None
    assert reason


def test_roslyn_payload_exactly_at_budget_is_parsed(tmp_path, monkeypatch):
    """A report whose byte length equals the budget is complete, not cut."""
    source, target, payload = _roslyn_json_payload(tmp_path)
    monkeypatch.setenv(
        "AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES", str(len(payload))
    )
    cmd = _roslyn_script_cmd(tmp_path, payload)

    graph, _reason = _build_dep_graph_roslyn(tmp_path, roslyn_cmd=cmd)

    assert graph is not None
    assert str(target) in graph[str(source)]["imports"]


def test_roslyn_invalid_utf8_within_budget_falls_back(tmp_path, monkeypatch):
    """Non-JSON bytes decode with replacement (unchanged) and parse-fail."""
    cmd = _roslyn_script_cmd(tmp_path, b"\xff\xfe not a roslyn report")

    graph, reason = _build_dep_graph_roslyn(tmp_path, roslyn_cmd=cmd)
    assert graph is None
    assert reason


@pytest.mark.parametrize(
    "allowed", [frozenset(), frozenset({"executes_project_build"})]
)
def test_untrusted_roslyn_cli_refused_before_spawn(tmp_path, monkeypatch, allowed):
    """The configured-CLI (cli) capability is the Roslyn consent."""
    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    calls: list = []

    def _fake_run(*args, **kwargs):
        calls.append(args)
        return _proc(b'{"files": []}')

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


def test_untrusted_roslyn_allowed_invokes_existing_runner(tmp_path, monkeypatch):
    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    source = (tmp_path / "Program.cs").resolve()
    source.write_text("class Program {}\n")
    payload = json.dumps(
        {"files": [{"file": str(source), "imports": []}]}
    ).encode()
    calls: list = []

    def _fake_run(*args, **kwargs):
        calls.append(args)
        return _proc(payload)

    monkeypatch.setattr(deps_mod, "run_bounded", _fake_run)
    monkeypatch.delenv("AMUSSIS_CSHARP_ROSLYN_CMD", raising=False)
    runtime = RuntimeContext(
        project_root=tmp_path,
        untrusted_project=True,
        allowed_tool_capabilities=frozenset({"cli"}),
    )
    with runtime_scope(runtime):
        _build_dep_graph_roslyn(tmp_path, "fake-roslyn --json")

    assert len(calls) == 1


@pytest.mark.parametrize("shape", ["files", "edges"])
def test_roslyn_edge_limit_reports_edge_budget_failure(tmp_path, monkeypatch, shape):
    source = (tmp_path / "Program.cs").resolve()
    targets = [str((tmp_path / name).resolve()) for name in ("A.cs", "B.cs")]
    if shape == "files":
        payload = {"files": [{"file": str(source), "imports": targets}]}
    else:
        payload = {
            "edges": [
                {"source": str(source), "target": target} for target in targets
            ]
        }
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_MAX_EDGES", "1")
    monkeypatch.setattr(
        deps_mod,
        "run_bounded",
        lambda *a, **k: _proc(json.dumps(payload).encode("utf-8")),
    )

    graph, reason = _build_dep_graph_roslyn(tmp_path)

    assert graph is None
    assert reason is not None
    assert reason.startswith(ROSLYN_EDGE_LIMIT_PREFIX)
    assert "edge budget" in reason
    assert "AMUSSIS_CSHARP_ROSLYN_MAX_EDGES=1" in reason


@pytest.mark.parametrize("payload", [b'{"files": []}', b'{"edges": []}'])
def test_roslyn_empty_report_is_clean_not_fallback(tmp_path, monkeypatch, payload):
    _write_heuristic_sources(tmp_path)
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(deps_mod, "run_bounded", lambda *a, **k: _proc(payload))

    graph, failure = _build_dep_graph_roslyn(tmp_path)
    assert graph == {}
    assert failure is None

    graph, failure = build_dep_graph_with_status(tmp_path)

    assert graph == {}
    assert failure is None


def test_untrusted_unparseable_roslyn_template_refused_before_argv(
    tmp_path, monkeypatch
):
    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    calls: list = []
    built: list = []

    def _record_build(*args, **kwargs):
        built.append(args)
        return None

    monkeypatch.setattr(deps_mod, "_build_roslyn_command", _record_build)
    monkeypatch.setattr(
        deps_mod, "run_bounded", lambda *a, **k: calls.append(a)
    )
    runtime = RuntimeContext(project_root=tmp_path, untrusted_project=True)
    with runtime_scope(runtime):
        result = _build_dep_graph_roslyn(tmp_path, 'cmd "unterminated')

    assert result == (None, None)
    assert built == []
    assert calls == []


def test_build_dep_graph_logs_static_fallback_warning(tmp_path, monkeypatch, caplog):
    program, service = _write_heuristic_sources(tmp_path)
    monkeypatch.setenv("AMUSSIS_CSHARP_ROSLYN_CMD", "fake-roslyn")
    monkeypatch.setattr(
        deps_mod,
        "run_bounded",
        lambda *a, **k: _proc(b"", returncode=1, stderr=b"failed"),
    )
    caplog.set_level(logging.WARNING, logger=deps_mod.__name__)

    graph = build_dep_graph(tmp_path)

    _assert_heuristic_edge(graph, program, service)
    assert any(
        "the Roslyn command exited with status 1" in record.getMessage()
        and "static fallback" in record.getMessage()
        for record in caplog.records
    )
