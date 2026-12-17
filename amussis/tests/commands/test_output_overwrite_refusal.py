"""Existing ``--output`` targets are refused without touching their bytes.

Plan, export, next, backlog and show all refuse an empty or occupied
``--output`` with a usage error (exit 2) before writing. These tests drive the
real CLI so the refusal, its exit code, the shared usage text, the channel
split and the single JSON error document are pinned end to end.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.base.exception_sets import EXIT_USAGE
from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[3]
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


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _scanned_fixture(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    state["scan_path"] = "."
    state["work_items"]["smells::src/sample.py::sample"] = {
        "kind": "issue",
        "detector": "smells",
        "file": "src/sample.py",
        "tier": 3,
        "confidence": "medium",
        "summary": "Sample finding",
        "detail": {},
        "status": "open",
    }
    state_file = root / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    return root, state_file


def _run_cli(root: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=root,
        env=_cli_env(root, tmp_path),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )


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

    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    document = json.loads(result.stdout)
    assert document["error"]["code"] == "usage"
    assert document["error"]["exit_code"] == EXIT_USAGE
    expected = _occupied_output_message(existing)
    assert document["error"]["message"] == expected
    assert _final_stderr_line(result.stderr) == expected
    assert existing.read_bytes() == _EXISTING_BYTES
