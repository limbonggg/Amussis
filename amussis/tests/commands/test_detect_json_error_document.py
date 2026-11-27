"""Commands the funnel owns answer a JSON refusal with a document, not silence.

The machine contract the CLI publishes is that stdout carries the payload and
stderr carries the prose.  ``status --json`` honoured it on both paths;
``detect --json`` and ``backlog --format json`` honoured it only on success.
A refused invocation -- ``detect large --json --path <nowhere>``, an unknown
detector name, or ``backlog --format json`` on a never-scanned project --
raised ``CommandError``, and the CLI's top-level funnel printed the message to
stderr and exited with the command's code and *nothing on stdout*.  So
``amussis ... --format json | jq`` got an empty input and a parse error, and a
wrapper could not tell "refused for a reason in the document" from "crashed
before it printed anything": the exit code was the only signal, and it does
not say which.

The fix is one funnel-level emit in ``cli.main``: when the invocation asked
for JSON from a command that does not self-emit, the refusal is written
through ``emit_document`` in the same shape ``status`` writes
(``{"error": {code, exit_code, message, details}}``), the prose still goes to
stderr, and the exit code still says it a third way.  It is gated on the
command rather than applied to every JSON flag because ``status --json`` and
``next --format json`` already emit their own document inside the command --
an ungated funnel would put two documents on stdout for one request, which is
worse than none.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.status.cmd as status_cmd_mod
import amussis.cli as cli_mod
from amussis.base.exception_sets import EXIT_BLOCKED, EXIT_USAGE


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scannable python project, with the CWD inside it."""
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "proj"\n', encoding="utf-8")
    (root / "pkg" / "a.py").write_text("def a():\n    return 1\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def invoke(project: Path, capsys):
    """Run the real funnel in *project*; return ``(exit_code, stdout, stderr)``.

    Every refusal path here ends in ``sys.exit``, so the funnel is driven
    in-process rather than by subprocess: the same code the binary runs, with
    ``capsys`` able to see both streams separately.
    """
    original = sys.argv

    def _run(*argv: str) -> tuple[int, str, str]:
        sys.argv = ["amussis", *argv]
        try:
            # A refusal leaves through ``sys.exit``; a success returns.
            try:
                cli_mod.main()
                code = 0
            except SystemExit as exc:
                code = int(exc.code or 0)
        finally:
            sys.argv = original
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


# ── The refusal is a document ──────────────────────────────────────────────


def test_an_unreadable_path_answers_with_the_error_document(invoke) -> None:
    missing = Path("/definitely/not/here")

    code, out, err = invoke("detect", "large", "--json", "--path", str(missing))

    assert code == EXIT_USAGE
    document = json.loads(out)
    assert document["error"]["code"] == "usage"
    assert document["error"]["exit_code"] == EXIT_USAGE
    assert str(missing) in document["error"]["message"]
    assert document["error"]["details"] == {}
    # The prose remedy is still on stderr, where diagnostics belong.
    assert "must point to an existing directory" in err


def test_an_unknown_detector_answers_with_the_error_document(invoke) -> None:
    code, out, err = invoke(
        "--lang", "python", "detect", "nonexistent_detector", "--json"
    )

    assert code == EXIT_USAGE
    document = json.loads(out)
    assert document["error"]["code"] == "usage"
    assert "nonexistent_detector" in document["error"]["message"]
    # The available names ride inside the message, so a consumer can offer them.
    assert "Available:" in document["error"]["message"]
    assert "Unknown detector" in err


def test_the_whole_stdout_is_one_document(invoke) -> None:
    """A stray prose line on stdout would corrupt the payload -- that is the
    reason the emit goes through ``emit_document`` and not ``print``."""
    _code, out, _err = invoke("detect", "large", "--json", "--path", "/nope")

    json.loads(out)  # raises if anything but one document was written
    assert out.endswith("\n")


def test_the_human_form_is_unchanged(invoke) -> None:
    """Without ``--json`` the refusal owes the caller no document."""
    code, out, err = invoke("detect", "large", "--path", "/nope")

    assert code == EXIT_USAGE
    assert out == ""
    assert "must point to an existing directory" in err


# ── Success must not gain a second document ────────────────────────────────


def test_a_successful_json_detect_still_answers_with_its_report(invoke, project) -> None:
    code, out, _err = invoke("detect", "large", "--json", "--path", str(project / "pkg"))

    assert code == 0, out
    document = json.loads(out)
    assert "error" not in document
    assert document["count"] == 0
    assert document["entries"] == []


# ── The shape is the one ``status`` publishes ──────────────────────────────


def test_the_document_has_the_status_shape() -> None:
    """One parser reads both commands: the payload is built identically.

    The contract for this fix is identity with
    ``status/cmd.py::_status_error_payload``, so pin it directly rather than
    trusting two independently written dicts to agree.
    """
    from amussis.base.exception_sets import UsageError

    exc = UsageError(
        "boom\n  detail line",
        details={"tool": "ruff", "returncode": 1},
    )

    assert cli_mod._command_error_document(exc) == status_cmd_mod._status_error_payload(exc)


def test_the_details_reach_the_document_as_a_copy() -> None:
    """Structured extras stay structured: a consumer must not parse prose.

    The document is built from a copy, so a downstream mutation cannot rewrite
    the exception's own payload.
    """
    from amussis.base.exception_sets import UsageError

    exc = UsageError("bad", details={"detector": "large"})
    document = cli_mod._command_error_document(exc)

    assert document["error"]["details"] == {"detector": "large"}
    document["error"]["details"]["detector"] = "smells"
    assert exc.details == {"detector": "large"}


def test_the_gate_covers_the_commands_that_do_not_self_emit() -> None:
    """``status``/``next`` self-emit; the funnel owns the other JSON modes.

    A command that already wrote its refusal and re-raised must stay out of
    the gate, or one request gets two documents.  A command with no
    in-command emission (``detect --json``, ``backlog --format json``) must be
    in it, in JSON mode only.
    """
    assert cli_mod._wants_error_document(SimpleNamespace(command="detect", json=True)) is True
    assert cli_mod._wants_error_document(SimpleNamespace(command="detect", json=False)) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog", format="json")) is True
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog", format="terminal")) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog", format="md")) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="status", json=True)) is False
    # ``next`` writes its own document inside ``cmd_next`` and re-raises.
    assert cli_mod._wants_error_document(SimpleNamespace(command="next", format="json")) is False
    # ``backlog`` defaults to terminal when ``--format`` is omitted.
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog")) is False


def test_status_json_refusal_prints_exactly_one_document(invoke) -> None:
    """End to end, the double-emit regression the gate exists to prevent.

    ``status --json`` on a never-scanned project writes its own document inside
    the command and re-raises.  An ungated funnel would append a second one and
    ``json.loads`` of stdout would fail, so this passing is the proof the two
    emits do not collide.
    """
    code, out, err = invoke("status", "--json")

    assert code == EXIT_BLOCKED
    document = json.loads(out)
    assert document["error"]["code"] == "blocked"
    assert "No scans yet" in err


# ── backlog joins the funnel, pre-dispatch refusals included ───────────────


def test_backlog_json_refusal_is_the_canonical_document(invoke) -> None:
    """The refusal is one document in the shape ``status`` publishes.

    Pinning the whole envelope (not only its fields) keeps the two funnels
    agreeing on the machine contract a consumer parses.
    """
    code, out, err = invoke("backlog", "--format", "json")

    assert code == EXIT_BLOCKED
    assert json.loads(out) == {
        "error": {
            "code": "blocked",
            "exit_code": EXIT_BLOCKED,
            "message": "No scans yet. Run: amussis scan",
            "details": {},
        }
    }
    # Prose still reaches stderr through the same funnel.
    assert "No scans yet. Run: amussis scan" in err


@pytest.mark.parametrize("argv", [("backlog",), ("backlog", "--format", "md")])
def test_backlog_prose_forms_do_not_gain_a_document(invoke, argv) -> None:
    """Only the machine channel is owed the document; terminal/md stay prose."""
    code, out, err = invoke(*argv)

    assert code == EXIT_BLOCKED
    assert out == ""
    assert "No scans yet. Run: amussis scan" in err


def test_a_predispatch_refusal_in_json_mode_is_the_same_document(invoke) -> None:
    """The funnel owns the contract, not just the dispatched handler.

    ``refuse_empty_target_args`` runs in ``cli.main`` before the command is
    dispatched, so this refusal never reaches ``cmd_backlog``.  A JSON caller
    must still get a parseable document, and the code on it must match the
    exit status rather than a generic failure.
    """
    code, out, err = invoke("backlog", "--format", "json", "--state", "")

    assert code == EXIT_USAGE
    document = json.loads(out)
    assert document["error"]["code"] == "usage"
    assert document["error"]["exit_code"] == EXIT_USAGE
    assert "--state must name a file" in document["error"]["message"]
    assert document["error"]["details"] == {}
    # The remedy is still prose on stderr.
    assert "--state must name a file" in err
