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

The fix is one funnel-level emit in ``cli.main``: a refusal is written
through ``emit_document`` in the same shape ``status`` writes
(``{"error": {code, exit_code, message, details}}``), the prose still goes to
stderr, and the exit code still says it a third way.  ``backlog --format
json`` has no in-command emission, so the funnel owns every refusal of it;
``detect --json`` is the same on its validation paths, but has one
self-emitting failure path: an external tool that printed real findings and
then died mid-run.  There the findings payload is already the complete
machine document (``count``/``entries``/``status``/``error_kind``/
``message``) and the refusal is the exit code plus stderr prose, so those
raises carry ``document_emitted=True`` and the funnel stays out -- an
envelope appended there corrupts stdout into two documents, which is the
regression these tests pin in both directions.  ``status --json`` and
``next --format json`` have self-emitting handler-time refusals (the
scan-required gate) that write their own document and re-raise; for those
the funnel owns only the refusals raised *before* dispatch, where nothing
has emitted yet.  The seam assumes the handler-time refusals on those
commands are the self-emitting ones; a handler-time refusal raised before
that emission is outside this contract.  An ungated funnel would put two
documents on stdout for one request; a silent one leaves stdout empty for
a refusal the handler never saw.  ``show --format json`` joins the
self-emitters: ``cmd_show`` writes its refusal document (payloadless views
included) and re-raises, and the funnel covers only its pre-dispatch gap.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.show.cmd as show_cmd_mod
import amussis.app.commands.status.cmd as status_cmd_mod
import amussis.cli as cli_mod
from amussis.base.exception_sets import EXIT_BLOCKED, EXIT_FAILURE, EXIT_USAGE
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult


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


def test_an_unreadable_path_answers_with_the_error_document(invoke) -> None:
    missing = Path("/definitely/not/here")

    code, out, err = invoke("detect", "large", "--json", "--path", str(missing))

    assert code == EXIT_USAGE
    document = json.loads(out)
    assert document["error"]["code"] == "usage"
    assert document["error"]["exit_code"] == EXIT_USAGE
    assert str(missing) in document["error"]["message"]
    assert document["error"]["details"] == {}
    assert "must point to an existing directory" in err


def test_an_unknown_detector_answers_with_the_error_document(invoke) -> None:
    code, out, err = invoke(
        "--lang", "python", "detect", "nonexistent_detector", "--json"
    )

    assert code == EXIT_USAGE
    document = json.loads(out)
    assert document["error"]["code"] == "usage"
    assert "nonexistent_detector" in document["error"]["message"]
    assert "Available:" in document["error"]["message"]
    assert "Unknown detector" in err


def test_the_whole_stdout_is_one_document(invoke) -> None:
    """A stray prose line on stdout would corrupt the payload -- that is the
    reason the emit goes through ``emit_document`` and not ``print``."""
    _code, out, _err = invoke("detect", "large", "--json", "--path", "/nope")

    json.loads(out)
    assert out.endswith("\n")


def test_the_human_form_is_unchanged(invoke) -> None:
    """Without ``--json`` the refusal owes the caller no document."""
    code, out, err = invoke("detect", "large", "--path", "/nope")

    assert code == EXIT_USAGE
    assert out == ""
    assert "must point to an existing directory" in err


def test_a_successful_json_detect_still_answers_with_its_report(invoke, project) -> None:
    code, out, _err = invoke("detect", "large", "--json", "--path", str(project / "pkg"))

    assert code == 0, out
    document = json.loads(out)
    assert "error" not in document
    assert document["count"] == 0
    assert document["entries"] == []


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
    assert cli_mod._command_error_document(exc) == show_cmd_mod._show_error_payload(exc)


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


def test_the_gate_owns_the_commands_that_do_not_self_emit() -> None:
    """``detect``/``backlog`` never write their own *refusal* document.

    ``detect`` does self-emit the findings payload when a tool dies mid-run,
    but that path carries ``document_emitted`` and is pinned separately; the
    *refusal* envelope is always the funnel's, in JSON mode only, whether the
    refusal was raised before or after dispatch.
    """
    assert cli_mod._wants_error_document(SimpleNamespace(command="detect", json=True)) is True
    assert cli_mod._wants_error_document(SimpleNamespace(command="detect", json=False)) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog", format="json")) is True
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog", format="terminal")) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog", format="md")) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="backlog")) is False


def test_the_gate_fills_only_the_predispatch_gap_for_self_emitters() -> None:
    """``status``/``next`` own their handler-time refusal, the funnel the gap.

    Before the handler runs nothing has emitted a document -- an empty
    ``--state`` is refused by ``cli.main`` itself -- so the funnel owes one.
    Once the handler has started, the self-emitting refusal paths write their
    own document and re-raise, so the funnel must stay out or one request
    gets two documents. Both commands now wrap every handler-time refusal.
    """
    status_json = SimpleNamespace(command="status", json=True)
    assert cli_mod._wants_error_document(status_json) is True
    assert cli_mod._wants_error_document(status_json, handler_started=True) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="status", json=False)) is False

    next_json = SimpleNamespace(command="next", format="json")
    assert cli_mod._wants_error_document(next_json) is True
    assert cli_mod._wants_error_document(next_json, handler_started=True) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="next", format="terminal")) is False
    assert cli_mod._wants_error_document(SimpleNamespace(command="next", format="md")) is False


def test_the_gate_covers_show_json_as_a_self_emitter() -> None:
    """``show`` self-emits handler-time refusals like ``next``/``status``.

    Both spellings (``--json`` / ``--format json``) count before dispatch,
    where the funnel owes the document; once ``cmd_show`` has started it
    owns the emission itself (payloadless views included), so the funnel
    stays out and stdout keeps exactly one document.
    """
    show_flag = SimpleNamespace(command="show", json=True)
    assert cli_mod._wants_error_document(show_flag) is True
    assert cli_mod._wants_error_document(show_flag, handler_started=True) is False
    assert cli_mod._wants_error_document(show_flag, document_emitted=True) is False

    show_format = SimpleNamespace(command="show", format="json")
    assert cli_mod._wants_error_document(show_format) is True
    assert cli_mod._wants_error_document(show_format, handler_started=True) is False

    assert cli_mod._wants_error_document(SimpleNamespace(command="show")) is False
    assert cli_mod._wants_error_document(
        SimpleNamespace(command="show", format="terminal")
    ) is False
    assert cli_mod._wants_error_document(
        SimpleNamespace(command="show", format="md")
    ) is False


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


@pytest.mark.parametrize(
    "argv",
    [
        ("next", "--format", "json", "--state", ""),
        ("status", "--json", "--state", ""),
        ("show", "--format", "json", "--state", ""),
        ("show", "--json", "--state", ""),
    ],
)
def test_self_emitting_json_commands_answer_a_predispatch_refusal_with_one_document(
    invoke, argv
) -> None:
    """``--state ""`` is refused in ``cli.main`` before any handler runs.

    Neither command's in-command emission is reachable from there, so before
    the seam the caller got exit 2 and an empty stdout.  ``json.loads`` of the
    whole stdout proves there is no second document appended either.
    """
    code, out, err = invoke(*argv)

    assert code == EXIT_USAGE
    document = json.loads(out)
    assert document["error"]["code"] == "usage"
    assert document["error"]["exit_code"] == EXIT_USAGE
    assert document["error"]["details"] == {}
    assert "--state must name a file" in document["error"]["message"]
    assert out.endswith("\n")
    assert "--state must name a file" in err


def test_show_json_refusal_prints_exactly_one_document(invoke) -> None:
    """``cmd_show`` self-emits and re-raises; the funnel must not add a second.

    The unscanned-project refusal is handler-time (the scan gate), the same
    seam ``next`` uses: ``json.loads`` of the whole stdout proves one
    document, and the preserved exit code says "blocked" a second way.
    """
    code, out, err = invoke("show", "src/a.py", "--format", "json")

    assert code == EXIT_BLOCKED
    assert json.loads(out) == {
        "error": {
            "code": "blocked",
            "exit_code": EXIT_BLOCKED,
            "message": "No scans yet. Run: amussis scan",
            "details": {},
        }
    }
    assert "No scans yet. Run: amussis scan" in err


def test_next_json_handler_refusal_prints_exactly_one_document(invoke) -> None:
    """``cmd_next`` self-emits and re-raises; the funnel must not add a second.

    This is the handler-started half of the seam end to end: a gate that
    emitted for every ``next`` JSON refusal would append a second document to
    this one.  The pre-dispatch half is covered by the parametrized test
    above.
    """
    code, out, err = invoke("next", "--format", "json")

    assert code == EXIT_BLOCKED
    assert json.loads(out) == {
        "error": {
            "code": "blocked",
            "exit_code": EXIT_BLOCKED,
            "message": "No scans yet. Run: amussis scan",
            "details": {},
        }
    }
    assert "No scans yet. Run: amussis scan" in err


@pytest.mark.parametrize(
    "argv",
    [
        ("next", "--state", ""),
        ("next", "--format", "md", "--state", ""),
        ("status", "--state", ""),
        ("show", "--state", ""),
    ],
)
def test_predispatch_refusal_in_prose_forms_gains_no_document(invoke, argv) -> None:
    """Only the machine channel is owed the document; terminal/md stay prose."""
    code, out, err = invoke(*argv)

    assert code == EXIT_USAGE
    assert out == ""
    assert "--state must name a file" in err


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
    assert "--state must name a file" in err


def _rust_project(root: Path) -> Path:
    """A Rust crate inside the invoked project root.

    ``refuse_target_outside_state_root`` refuses a ``--path`` outside the
    project the invocation anchored, so the crate has to be written *into*
    the fixture project, not beside it.
    """
    (root / "src").mkdir(exist_ok=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname = "probe"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (root / "src" / "main.rs").write_text("fn main() {}\n", encoding="utf-8")
    return root


def _failed_tool_result(file: str) -> ToolRunResult:
    """A tool that printed one diagnostic and then died mid-run."""
    return ToolRunResult(
        entries=[
            {
                "file": file,
                "line": 1,
                "message": "example diagnostic",
            }
        ],
        status="error",
        error_kind="tool_failed",
        message="the tool exited with code 101 after printing 1 diagnostics",
        returncode=101,
    )


def test_a_rust_tool_failure_answers_with_exactly_one_document(
    invoke, project, monkeypatch
) -> None:
    """The handler prints the findings payload *then* refuses by exit code.

    ``cargo check`` exits non-zero *because* it found errors, so the findings
    must keep reaching stdout -- they are real.  The refusal is then the
    process exit, which makes this run a handler-time self-emitting path:
    the payload already carries ``status``/``error_kind``/``message``, and a
    funnel that appends the error envelope corrupts stdout into two JSON
    documents.  ``json.loads`` of the whole stdout is the proof there is only
    one.
    """
    root = _rust_project(project)
    from amussis.languages.rust import commands as rust_commands

    def fake_run(command, scan_path, parser, **kwargs):
        del command, scan_path, parser, kwargs
        return _failed_tool_result("src/main.rs")

    monkeypatch.setattr(rust_commands, "run_cargo_result", fake_run)

    code, out, err = invoke(
        "--lang", "rust", "detect", "cargo_error", "--json", "--path", str(root)
    )

    assert code == EXIT_FAILURE
    document = json.loads(out)
    assert document["count"] == 1
    assert document["entries"][0]["file"] == "src/main.rs"
    assert document["status"] == "error"
    assert document["error_kind"] == "tool_failed"
    assert "error" not in document
    assert "did not finish" in err
    assert "NOT a clean result" in err


def test_a_cxx_tool_failure_answers_with_exactly_one_document(
    invoke, project, monkeypatch
) -> None:
    """The cxx tool commands share the print-then-refuse shape.

    ``cppcheck`` parsing output and then exiting non-zero is the same
    incomplete-run contract as the rust tools, through a different module, so
    the single-document proof has to hold for both.
    """
    root = project
    (root / "main.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
    from amussis.languages.cxx import commands as cxx_commands

    def fake_run(cmd, scan_path, parser, **kwargs):
        del cmd, scan_path, parser, kwargs
        return _failed_tool_result("main.c")

    monkeypatch.setattr(cxx_commands, "run_tool_result", fake_run)

    def fake_argv(tool, args, scan_path, parser, **kwargs):
        return fake_run(shlex.join([tool, *args]), scan_path, parser, **kwargs)

    monkeypatch.setattr(cxx_commands, "run_tool_argv", fake_argv)

    code, out, err = invoke(
        "--lang", "cxx", "detect", "cppcheck", "--json", "--path", str(root)
    )

    assert code == EXIT_FAILURE
    document = json.loads(out)
    assert document["count"] == 1
    assert document["entries"][0]["file"] == "main.c"
    assert document["status"] == "error"
    assert document["error_kind"] == "tool_failed"
    assert "error" not in document
    assert "did not run to completion" in err


def test_a_missing_tool_still_answers_with_the_error_document(
    invoke, project, monkeypatch
) -> None:
    """A tool that never printed anything is the funnel's refusal, not the
    handler's: nothing emitted a document yet, so the funnel owes one.

    This is the other half of the single-document seam -- a gate that went
    silent for every handler-time ``detect`` failure would make *this* stdout
    empty, trading one corruption for another.
    """
    root = _rust_project(project)
    from amussis.languages.rust import commands as rust_commands

    def fake_run(command, scan_path, parser, **kwargs):
        del command, scan_path, parser, kwargs
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_not_found",
            message="`cargo` is not installed",
        )

    monkeypatch.setattr(rust_commands, "run_cargo_result", fake_run)

    code, out, err = invoke(
        "--lang", "rust", "detect", "cargo_error", "--json", "--path", str(root)
    )

    assert code == EXIT_FAILURE
    document = json.loads(out)
    assert document["error"]["code"] == "failure"
    assert document["error"]["exit_code"] == EXIT_FAILURE
    assert "tool_not_found" in document["error"]["message"]
    assert "did not run to completion" in err


def test_a_successful_tool_run_still_answers_with_one_document(
    invoke, project, monkeypatch
) -> None:
    """The seam must not regress the clean path: one payload, exit 0."""
    root = _rust_project(project)
    from amussis.languages.rust import commands as rust_commands

    def fake_run(command, scan_path, parser, **kwargs):
        del command, scan_path, parser, kwargs
        return ToolRunResult(
            entries=[{"file": "src/main.rs", "line": 1, "message": "a warning"}],
            status="ok",
        )

    monkeypatch.setattr(rust_commands, "run_cargo_result", fake_run)

    code, out, _err = invoke(
        "--lang", "rust", "detect", "cargo_error", "--json", "--path", str(root)
    )

    assert code == 0, out
    document = json.loads(out)
    assert "error" not in document
    assert document["count"] == 1
    assert document["entries"][0]["file"] == "src/main.rs"


def test_the_gate_defers_to_a_document_already_emitted() -> None:
    """The marker is the seam: a raise that already wrote the payload owns
    stdout for that invocation, so the funnel must stay out.

    A raise that follows no emission -- the marker absent, the default -- keeps
    the funnel in exactly as before, whichever command it is: the suppression
    is about what happened, not about the command.
    """
    detect_json = SimpleNamespace(command="detect", json=True)
    backlog_json = SimpleNamespace(command="backlog", format="json")

    assert cli_mod._wants_error_document(detect_json, document_emitted=True) is False
    assert cli_mod._wants_error_document(detect_json) is True
    assert cli_mod._wants_error_document(backlog_json, document_emitted=True) is False
    assert cli_mod._wants_error_document(backlog_json) is True


def test_the_error_carries_the_emission_marker() -> None:
    """The funnel reads the marker off the exception, so it has to be there.

    Pinning the attribute (rather than trusting the integration tests alone)
    keeps a renamed or dropped constructor kwarg from silently reverting the
    gate to ``False``-as-default behaviour -- which would look fine for every
    refusal and only corrupt the print-then-refuse path.
    """
    from amussis.base.exception_sets import CommandError

    assert CommandError("boom").document_emitted is False
    assert CommandError("boom", document_emitted=True).document_emitted is True
    exc = CommandError("boom", document_emitted=True)
    assert cli_mod._wants_error_document(
        SimpleNamespace(command="detect", json=True),
        document_emitted=exc.document_emitted,
    ) is False


def test_the_gate_covers_plan_resolve_predispatch_and_review_json() -> None:
    plan_resolve = SimpleNamespace(
        command="plan", plan_action="resolve", json=True
    )
    assert cli_mod._wants_error_document(plan_resolve) is True
    assert cli_mod._wants_error_document(plan_resolve, handler_started=True) is True
    assert cli_mod._wants_error_document(plan_resolve, document_emitted=True) is False

    review_json = SimpleNamespace(
        command="review", format="json", json=False, coverage=False
    )
    assert cli_mod._wants_error_document(review_json) is True
    assert cli_mod._wants_error_document(review_json, handler_started=True) is True
    assert cli_mod._wants_error_document(review_json, document_emitted=True) is False


def test_plan_resolve_json_predispatch_refusal_emits_one_document(invoke) -> None:
    code, out, err = invoke(
        "plan", "--state", "", "resolve", "unused::a.py::x", "--json"
    )

    assert code == EXIT_USAGE
    error = json.loads(out)["error"]
    assert error["code"] == "usage"
    assert error["exit_code"] == EXIT_USAGE
    assert out.count('"error"') == 1
    assert "--state" in err


def test_plan_resolve_json_dispatcher_output_refusal_emits_one_document(
    invoke, project
) -> None:
    code, out, err = invoke(
        "plan",
        "--output",
        str(project / "plan.txt"),
        "resolve",
        "unused::a.py::x",
        "--json",
    )

    assert code == EXIT_USAGE
    error = json.loads(out)["error"]
    assert error["code"] == "usage"
    assert error["exit_code"] == EXIT_USAGE
    assert out.count('"error"') == 1
    assert "--output is not supported" in err


def test_status_json_handler_time_refusal_emits_one_document(
    invoke, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AMUSSIS_UNTRUSTED_PROJECT", "maybe")

    code, out, err = invoke("status", "--json")

    assert code == EXIT_USAGE
    error = json.loads(out)["error"]
    assert error["code"] == "usage"
    assert error["exit_code"] == EXIT_USAGE
    assert out.count('"error"') == 1
    assert "AMUSSIS_UNTRUSTED_PROJECT" in err


def test_review_non_coverage_json_early_refusal_emits_one_document(invoke) -> None:
    code, out, err = invoke(
        "review", "--format", "json", "--path", "/definitely/not/here"
    )

    assert code == EXIT_USAGE
    error = json.loads(out)["error"]
    assert error["code"] == "usage"
    assert error["exit_code"] == EXIT_USAGE
    assert out.count('"error"') == 1
    assert "outside the active project root" in err


def test_skill_install_json_write_refusal_emits_one_document(invoke, project) -> None:
    blocked = project / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")

    code, out, err = invoke("skill", "install", "--json", "--path", str(blocked))

    assert code == EXIT_USAGE
    error = json.loads(out)["error"]
    assert error["code"] == "usage"
    assert error["exit_code"] == EXIT_USAGE
    assert out.count('"error"') == 1
    assert "Could not write skill document" in err
