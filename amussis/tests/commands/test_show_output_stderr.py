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

import pytest

from amussis.app.commands.show.render import write_show_output_file
from amussis.tests.commands._cli_test_support import (
    JSON_STDOUT_ARGVS,
    _assert_show_output_payload,
    _run_cli,
    _run_show_output,
    _scanned_fixture,
)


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
    fixture = _scanned_fixture(tmp_path)
    out_file = tmp_path / "result.json"

    result = _run_show_output(fixture, tmp_path, out_file)
    assert result.returncode == 0, result.stdout + result.stderr

    _assert_show_output_payload(out_file, canonical=True)


@pytest.mark.parametrize(
    "json_argv", JSON_STDOUT_ARGVS, ids=["json-flag", "format-json"]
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
    fixture = _scanned_fixture(tmp_path)
    out_file = tmp_path / "result.json"

    result = _run_show_output(fixture, tmp_path, out_file, *json_argv)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""
    assert "Wrote 1 issues to" in result.stderr
    payload = _assert_show_output_payload(out_file)
    assert payload["command"] == "show"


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
