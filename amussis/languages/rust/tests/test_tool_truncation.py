"""Truncated tool output must remain reduced coverage with an actionable reason."""

from __future__ import annotations

from types import SimpleNamespace

from amussis.base.process_runner import (
    DEFAULT_MAX_OUTPUT_BYTES,
    BoundedCompletedProcess,
)
from amussis.languages._framework.generic_parts.tool_factories import (
    _record_tool_failure_coverage,
)
from amussis.languages._framework.generic_parts.tool_runner import run_tool_result


def _truncated_result(tmp_path):
    def truncated_runner(*_args, **_kwargs):
        return BoundedCompletedProcess(
            ["/bin/true"], 0, "partial", "", output_truncated=True
        )

    return run_tool_result(
        "/bin/true",
        tmp_path,
        lambda _output, _path: [],
        run_subprocess=truncated_runner,
    )


def test_truncated_tool_message_names_the_cap_and_remedy(tmp_path) -> None:
    result = _truncated_result(tmp_path)

    assert result.status == "error"
    assert result.error_kind == "output_truncated"
    assert result.message is not None
    assert str(DEFAULT_MAX_OUTPUT_BYTES) in result.message
    assert "byte" in result.message
    assert "narrow the scan scope" in result.message
    assert "--exclude" in result.message
    assert "max_output_bytes" not in result.message
    assert "larger" not in result.message


def test_cargo_metadata_truncation_names_cap_and_remedy(tmp_path, monkeypatch) -> None:
    import amussis.languages.rust.tools as rust_tools

    monkeypatch.setattr(
        rust_tools,
        "resolve_command_argv",
        lambda *_a, **_k: ["cargo", "metadata"],
    )
    monkeypatch.setattr(rust_tools, "find_workspace_root", lambda path: path)

    def truncated_runner(argv, **_kwargs):
        return BoundedCompletedProcess(argv, 0, "{}", "", output_truncated=True)

    result, packages, members, metadata = rust_tools._run_cargo_metadata(
        tmp_path, run_subprocess=truncated_runner
    )

    assert result is not None
    assert result.status == "error"
    assert result.error_kind == "output_truncated"
    assert result.message is not None
    assert "cargo metadata" in result.message
    assert str(DEFAULT_MAX_OUTPUT_BYTES) in result.message
    assert "narrow the scan scope" in result.message
    assert "--exclude" in result.message
    assert packages == [] and members == [] and metadata == {}


def test_truncated_coverage_summary_keeps_reason_and_adds_action(tmp_path) -> None:
    result = _truncated_result(tmp_path)
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])

    _record_tool_failure_coverage(
        lang,
        detector="clippy_pedantic",
        label="cargo clippy (pedantic backlog)",
        result=result,
    )

    record = lang.detector_coverage["clippy_pedantic"]
    assert record["status"] == "reduced"
    assert record["reason"] == "output_truncated"
    assert record["summary"].count("cargo clippy (pedantic backlog)") == 1
    assert str(DEFAULT_MAX_OUTPUT_BYTES) in record["summary"]
    assert "narrow the scan scope" in record["summary"]
    assert "--exclude" in record["summary"]
    assert "max_output_bytes" not in record["summary"]
    assert "larger" not in record["summary"]
