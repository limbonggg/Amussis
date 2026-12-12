"""Flag combinations ``status`` must refuse instead of silently ignoring.

Two contracts:

* ``status --by-language`` reads one ``state-<lang>.json`` per detected
  language. ``--state`` names one file and ``--lang`` pins one language, so
  either flag would be discarded by the sweep; a usage error names the flag.
* ``status --json`` with an explicit, unknown ``--lang`` used to fall back to
  the sole existing language state file: the command answered about python
  while the invocation said ``klingon``. The terminal form already refused
  the unknown name; the JSON form must refuse it the same way.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.cli as cli_mod
import amussis.app.commands.status.cmd as status_cmd_mod
from amussis.base.exception_sets import EXIT_USAGE, UsageError
from amussis.state_io import empty_state


def _run_cli(monkeypatch, project: Path, argv: list[str]) -> int:
    """Run the real CLI in-process and return its exit code."""
    monkeypatch.chdir(project)
    monkeypatch.setenv("AMUSSIS_ROOT", str(project))
    monkeypatch.setattr(sys, "argv", ["amussis", *argv])
    try:
        cli_mod.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


@pytest.mark.parametrize(
    ("attribute", "value", "flag"),
    [
        ("state", "state-python.json", "--state"),
        ("lang", "python", "--lang"),
    ],
)
def test_by_language_refuses_a_flag_it_would_ignore(
    monkeypatch, attribute: str, value: str, flag: str
) -> None:
    def _must_not_run(*_args, **_kwargs):  # pragma: no cover - reached on regression
        raise AssertionError(f"{flag} was accepted by --by-language")

    monkeypatch.setattr(status_cmd_mod, "_cmd_status_by_language", _must_not_run)
    args = SimpleNamespace(by_language=True, **{attribute: value})

    with pytest.raises(UsageError) as excinfo:
        status_cmd_mod.cmd_status(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert flag in excinfo.value.message
    assert "--by-language" in excinfo.value.message


def test_json_with_unknown_explicit_lang_refuses_instead_of_falling_back(
    monkeypatch, tmp_path: Path, capsys
) -> None:
    """``--lang klingon`` must not answer with python's state file."""
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_count"] = 1
    state["stats"] = {"open": 0, "total": 0}
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    (state_dir / "state-python.json").write_text(
        json.dumps(state), encoding="utf-8"
    )

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["--lang", "klingon", "status", "--json"]
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE, captured.err
    # C3: a JSON-mode refusal owes exactly one error document on stdout;
    # the old empty-stdout pin asserted the defect itself.
    assert '"error"' in captured.out
    assert "usage" in captured.out
    assert "klingon" in captured.err
