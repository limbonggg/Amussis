"""Shared CLI harness for command tests spawning ``python -m amussis``."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from amussis.base.exception_sets import EXIT_USAGE
from amussis.engine._state.schema import empty_state
from amussis.tests._cli_harness import cli_env, run_cli
from amussis.tests.commands._project_state_fixtures import write_state

JSON_STDOUT_ARGVS = (("--json",), ("--format", "json"))


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    """Return a child environment rooted entirely inside the fixture."""
    return cli_env(root, tmp_path)


def _run_cli(root: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the real CLI from *root* with captured output and no bytecode writes."""
    return run_cli(tmp_path, root, *args, timeout=120)


def _scanned_fixture(tmp_path: Path) -> tuple[Path, Path]:
    """Create a minimal project plus a scanned state file holding one open issue.

    The state file lives in the project's own ``.amussis`` directory because
    ``--state`` is a write door: a state-shaped path outside a state directory
    is refused (exit ``2``) before it is read.
    """
    root = tmp_path / "project"
    source = root / "src" / "sample.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("def answer():\n    return 42\n", encoding="utf-8")

    state = empty_state()
    state.update(
        {
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_metadata": {"source": "scan"},
            "scan_path": ".",
        }
    )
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
    return root, write_state(root, state)


def _run_show_output(
    fixture: tuple[Path, Path],
    tmp_path: Path,
    out_file: Path,
    *extra_args: str,
) -> subprocess.CompletedProcess[str]:
    """Run ``show src/sample.py --output`` against a scanned fixture."""
    root, state_file = fixture
    return _run_cli(
        root,
        tmp_path,
        "show",
        "src/sample.py",
        "--state",
        str(state_file),
        "--output",
        str(out_file),
        *extra_args,
    )


def _assert_show_output_payload(
    out_file: Path, *, canonical: bool = False
) -> dict:
    """Assert *out_file* holds the one-match show payload and return it."""
    raw = out_file.read_text(encoding="utf-8")
    payload = json.loads(raw)
    if canonical:
        assert raw == json.dumps(payload, indent=2) + "\n"
    assert payload["query"] == "src/sample.py"
    assert payload["total"] == 1
    assert "src/sample.py" in payload["by_file"]
    return payload


def _assert_usage_error_document(
    result: subprocess.CompletedProcess[str], *, expected_message: str | None = None
) -> dict:
    """Assert the CLI answered a usage refusal with one JSON error document."""
    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    document = json.loads(result.stdout)
    assert document["error"]["code"] == "usage"
    assert document["error"]["exit_code"] == EXIT_USAGE
    if expected_message is not None:
        assert document["error"]["message"] == expected_message
    return document
