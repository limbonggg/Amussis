"""``amussis show --output`` must keep stdout free of prose.

``show --output FILE`` writes the JSON payload to FILE and prints one
confirmation line about it. That confirmation is a terminal message about a
file, not part of the payload, so it belongs on stderr: while it was printed
on stdout, ``amussis show ... --output F | jq`` failed on prose. The
sibling command already had this contract (``app/commands/next/output.py``
documents the same reason); these tests pin it for ``show``.

Two levels are covered:

* the unit (``write_show_output_file``) -- stdout stays empty, the
  confirmation lands on stderr, and the file bytes are exactly the payload;
* the real CLI -- the two channels are captured separately by the OS, so a
  merge (``2>&1``) cannot hide a leak.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.app.commands.show.render import write_show_output_file
from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_write_show_output_file_keeps_stdout_empty(tmp_path, capsys) -> None:
    """The confirmation is a stderr message; stdout carries nothing at all."""
    out_file = tmp_path / "result.json"
    payload = {
        "query": "src/sample.py",
        "total": 1,
        "by_file": {"src/sample.py": [{"id": "smells::src/sample.py::sample"}]},
    }

    assert write_show_output_file(str(out_file), payload, 1) is True

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Wrote 1 issues to" in captured.err
    assert str(out_file) in captured.err


def test_write_show_output_file_leaves_the_payload_bytes_untouched(
    tmp_path, capsys
) -> None:
    """Only the channel of the confirmation changes; the file is byte-identical."""
    out_file = tmp_path / "result.json"
    payload = {"query": "src/sample.py", "total": 0, "by_file": {}}

    write_show_output_file(str(out_file), payload, 0)

    capsys.readouterr()
    raw = out_file.read_text(encoding="utf-8")
    assert raw == json.dumps(payload, indent=2) + "\n"
    assert json.loads(raw) == payload


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    """Return a child environment rooted entirely inside the fixture."""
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
    """A minimal project plus a scanned state file holding one open issue.

    The state file sits in the project's own ``.amussis`` directory.  It
    cannot live at ``tmp_path / "state.json"``: ``--state`` is a write door, so
    a state-shaped name outside any state directory is refused (exit ``2``)
    before it is read, and these tests want a state the command actually loads.
    """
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


def test_show_output_puts_the_confirmation_on_stderr(tmp_path) -> None:
    """With ``--output``, stdout has no prose and the confirmation is on stderr."""
    root, state_file = _scanned_fixture(tmp_path)
    out_file = tmp_path / "result.json"

    result = _run_cli(
        root,
        tmp_path,
        "show",
        "src/sample.py",
        "--state",
        str(state_file),
        "--output",
        str(out_file),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""
    assert "Wrote" not in result.stdout
    assert "Wrote 1 issues to" in result.stderr
    assert str(out_file) in result.stderr


def test_show_output_file_holds_the_json_payload(tmp_path) -> None:
    """The file is the payload: valid JSON, canonical bytes, unchanged content."""
    root, state_file = _scanned_fixture(tmp_path)
    out_file = tmp_path / "result.json"

    result = _run_cli(
        root,
        tmp_path,
        "show",
        "src/sample.py",
        "--state",
        str(state_file),
        "--output",
        str(out_file),
    )
    assert result.returncode == 0, result.stdout + result.stderr

    raw = out_file.read_text(encoding="utf-8")
    payload = json.loads(raw)
    assert raw == json.dumps(payload, indent=2) + "\n"
    assert payload["query"] == "src/sample.py"
    assert payload["total"] == 1
    assert "src/sample.py" in payload["by_file"]


@pytest.mark.parametrize(
    "json_argv",
    [("--json",), ("--format", "json")],
    ids=["json-flag", "format-json"],
)
def test_show_output_with_json_flag_still_writes_only_the_file(
    tmp_path, json_argv
) -> None:
    """``--output`` stays file-only even when JSON stdout was also asked for.

    The payload document is the file's; asking for it as JSON does not
    duplicate it onto stdout (stdout stays empty, the confirmation stays
    on stderr) -- the stdout form is only for invocations without
    ``--output``.
    """
    root, state_file = _scanned_fixture(tmp_path)
    out_file = tmp_path / "result.json"

    result = _run_cli(
        root,
        tmp_path,
        "show",
        "src/sample.py",
        "--state",
        str(state_file),
        "--output",
        str(out_file),
        *json_argv,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""
    assert "Wrote 1 issues to" in result.stderr
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["command"] == "show"
    assert payload["query"] == "src/sample.py"
    assert payload["total"] == 1
    assert "src/sample.py" in payload["by_file"]


def test_show_without_output_still_writes_prose_to_stdout(tmp_path) -> None:
    """The terminal path is the product's main surface: it stays on stdout."""
    root, state_file = _scanned_fixture(tmp_path)

    result = _run_cli(
        root, tmp_path, "show", "src/sample.py", "--state", str(state_file)
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 open issues matching 'src/sample.py'" in result.stdout
    assert "Wrote" not in result.stdout
    assert "Wrote" not in result.stderr
