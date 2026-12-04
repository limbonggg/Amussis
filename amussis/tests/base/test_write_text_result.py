"""The one shared ``safe_write_text``-based writer helper.

``write_text_result`` owns the write-plus-error-translation the command
surface used to copy into private ``_write_*`` helpers: write atomically,
report success as ``OutputResult(ok=True, status="written")``, translate
``OSError`` into ``OutputResult(ok=False, status="error")`` with the
caller-owned ``error_kind``. Raising paths (fixers, packet snapshots) keep
their deliberate per-site variance; this helper is for the result contract.
"""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.write_result import write_text_result


def test_write_text_result_writes_atomically_and_reports_written(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "out.txt"

    result = write_text_result(target, "payload\n", error_kind="test_write_error")

    assert target.read_text(encoding="utf-8") == "payload\n"
    assert result.ok is True
    assert result.status == "written"
    assert result.error_kind is None
    assert result.message == f"wrote {target}"
    assert not list(tmp_path.glob("**/*.tmp"))


def test_write_text_result_honours_custom_written_message(tmp_path: Path) -> None:
    target = tmp_path / "out.json"

    result = write_text_result(
        target,
        "{}\n",
        error_kind="query_write_error",
        written_message=f"query payload written to {target}",
    )

    assert result.message == f"query payload written to {target}"


def test_write_text_result_translates_oserror_into_the_result(tmp_path: Path) -> None:
    target = tmp_path / "blocked"
    target.mkdir()

    result = write_text_result(target, "x", error_kind="visualization_write_error")

    assert result.ok is False
    assert result.status == "error"
    assert result.error_kind == "visualization_write_error"
    assert result.message


def test_write_text_result_uses_the_injected_writer(tmp_path: Path) -> None:
    calls: list[tuple[object, str]] = []

    def recording_writer(filepath: object, content: str) -> None:
        calls.append((filepath, content))

    result = write_text_result(
        tmp_path / "ignored",
        "body",
        error_kind="test_write_error",
        write_fn=recording_writer,
    )

    assert calls == [(tmp_path / "ignored", "body")]
    assert result.ok is True


def test_write_text_result_propagates_injected_writer_failure(tmp_path: Path) -> None:
    def broken_writer(_filepath: object, _content: str) -> None:
        raise OSError("disk full")

    result = write_text_result(
        tmp_path / "x",
        "body",
        error_kind="test_write_error",
        write_fn=broken_writer,
    )

    assert result.ok is False
    assert result.message == "disk full"
