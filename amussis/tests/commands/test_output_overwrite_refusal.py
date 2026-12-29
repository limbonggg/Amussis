"""Existing ``--output`` targets are refused without touching their bytes.

Plan, export, next, backlog and show all refuse an empty or occupied
``--output`` with a usage error (exit 2) before writing. These tests drive the
real CLI so the refusal, its exit code, the shared usage text, the channel
split and the single JSON error document are pinned end to end.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis.base.exception_sets import EXIT_USAGE
from amussis.tests.commands._cli_test_support import (
    _assert_usage_error_document,
    _run_cli,
    _scanned_fixture,
)

_EXISTING_BYTES = b"do not overwrite me\n"
_EMPTY_OUTPUT_MESSAGE = (
    "--output must name a file; an empty value is not a path. "
    "Pass a real file, or omit --output to print to stdout."
)


def _occupied_output_message(output: Path) -> str:
    return (
        f"{output} already exists — refusing to overwrite. "
        "Choose a different filename with `--output <file>`, or move "
        "the existing file aside."
    )


def _final_stderr_line(stderr: str) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return lines[-1] if lines else ""


_COMMANDS = [
    pytest.param(["plan"], id="plan"),
    pytest.param(["export"], id="export"),
    pytest.param(["next"], id="next"),
    pytest.param(["backlog"], id="backlog"),
    pytest.param(["show", "src/sample.py"], id="show"),
]

_JSON_COMMANDS = [
    pytest.param(["next"], id="next"),
    pytest.param(["backlog"], id="backlog"),
    pytest.param(["show", "src/sample.py"], id="show"),
]


@pytest.mark.parametrize("command", _COMMANDS)
def test_empty_output_is_refused_with_shared_usage_text(
    tmp_path: Path, command: list[str]
) -> None:
    root, state_file = _scanned_fixture(tmp_path)

    result = _run_cli(
        root,
        tmp_path,
        *command,
        "--state",
        str(state_file),
        "--output",
        "",
    )

    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    assert result.stdout == ""
    assert _final_stderr_line(result.stderr) == _EMPTY_OUTPUT_MESSAGE


@pytest.mark.parametrize("command", _COMMANDS)
def test_terminal_output_refuses_existing_file_without_touching_it(
    tmp_path: Path, command: list[str]
) -> None:
    root, state_file = _scanned_fixture(tmp_path)
    existing = tmp_path / "existing.json"
    existing.write_bytes(_EXISTING_BYTES)

    result = _run_cli(
        root,
        tmp_path,
        *command,
        "--state",
        str(state_file),
        "--output",
        str(existing),
    )

    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    assert result.stdout == ""
    assert _final_stderr_line(result.stderr) == _occupied_output_message(existing)
    assert existing.read_bytes() == _EXISTING_BYTES


@pytest.mark.parametrize("command", _JSON_COMMANDS)
def test_json_output_refuses_existing_file_with_one_error_document(
    tmp_path: Path, command: list[str]
) -> None:
    root, state_file = _scanned_fixture(tmp_path)
    existing = tmp_path / "existing.json"
    existing.write_bytes(_EXISTING_BYTES)

    result = _run_cli(
        root,
        tmp_path,
        *command,
        "--state",
        str(state_file),
        "--format",
        "json",
        "--output",
        str(existing),
    )

    expected = _occupied_output_message(existing)
    _assert_usage_error_document(result, expected_message=expected)
    assert _final_stderr_line(result.stderr) == expected
    assert existing.read_bytes() == _EXISTING_BYTES
