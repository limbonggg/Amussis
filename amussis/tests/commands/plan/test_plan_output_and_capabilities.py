"""Contract tests for `plan --output` and for missing optional capabilities.

The contract shipped here (one rule for every plan subcommand):

* ``--output FILE`` is honoured by the plan commands that produce a document:
  ``plan`` (no subcommand), ``plan queue``, ``plan show`` and
  ``plan cluster export NAME``. The report goes to the file instead of stdout,
  and an existing file is never overwritten.
* Every other plan subcommand refuses ``--output`` with a usage error (exit 2)
  that names the flag. The flag used to be dropped on the floor: the report was
  printed to stdout, the file the help promised was never written, and the
  command exited 0.
* A missing optional capability (PyYAML) is a failure (exit 2) reported on
  stderr -- never prose on stdout, and never a file written.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

import amussis.app.commands.plan.cmd as plan_cmd
from amussis import cli
from amussis.base.exception_sets import EXIT_USAGE, UsageError
from amussis.cli import create_parser
from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state

ISSUE_ID = "review::src/frontend.rs::ownership"


def _subparsers_of(parser):
    """The subcommand parsers registered on *parser*, keyed by name."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _subparser(parser, *path):
    """Walk down the subcommand chain, e.g. ``_subparser(p, "plan", "queue")``."""
    current = parser
    for name in path:
        current = _subparsers_of(current)[name]
    return current


def _write_scanned_project(root: Path) -> None:
    """A scanned project with one queued issue and one cluster."""
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state = empty_state()
    state["scan_metadata"]["rust"] = {
        "scan_path": ".",
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_count": 1,
        "deferred_scans_since_boundary": 0,
        "last_deferred_scan": None,
    }
    state["work_items"][ISSUE_ID] = {
        "id": ISSUE_ID,
        "status": "open",
        "detector": "review",
        "file": "src/frontend.rs",
        "summary": "frontend ownership defect",
        "confidence": "high",
        "tier": 3,
        "detail": {"dimension": "design_coherence"},
    }
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    plan = empty_plan()
    plan["queue_order"] = [ISSUE_ID]
    plan["refresh_state"]["lifecycle_phase"] = "execute"
    plan["clusters"]["alpha"] = {
        "issue_ids": [ISSUE_ID],
        "action_steps": [{"title": "A"}],
        "description": "alpha cluster",
    }
    save_plan(plan, state_dir / "plan.json")


def _run_cli(monkeypatch, root: Path, argv: list[str]) -> int:
    """Run the CLI in-process and return its exit code."""
    monkeypatch.chdir(root)
    monkeypatch.setattr("sys.argv", ["amussis", "--lang", "rust", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


_ACTION_CASES = [
    (action, None) for action in sorted(plan_cmd._PLAN_ACTION_HANDLERS)
] + [
    ("cluster", "export"),
    ("cluster", "list"),
    ("cluster", "create"),
]


@pytest.mark.parametrize(
    ("action", "cluster_action"), _ACTION_CASES, ids=lambda value: str(value)
)
def test_every_plan_action_honours_or_refuses_the_output_flag(
    monkeypatch, tmp_path, action, cluster_action
):
    """No plan subcommand may silently ignore ``--output``.

    The document commands write the file; the rest refuse the flag with a
    usage error. Either way the command never exits successfully with the
    file unwritten.
    """
    target = tmp_path / "report.txt"
    monkeypatch.setitem(
        plan_cmd._PLAN_ACTION_HANDLERS, action, lambda args: print("REPORT LINE")
    )
    args = argparse.Namespace(
        plan_action=action,
        cluster_action=cluster_action,
        output=str(target),
    )

    writes_a_document = action in {"queue", "show", "schema"} or (
        action == "cluster" and cluster_action == "export"
    )

    if writes_a_document:
        plan_cmd.cmd_plan(args)
        assert target.exists()
        assert "REPORT LINE" in target.read_text(encoding="utf-8")
    else:
        with pytest.raises(UsageError) as excinfo:
            plan_cmd.cmd_plan(args)
        assert excinfo.value.exit_code == EXIT_USAGE
        assert "--output" in excinfo.value.message
        assert not target.exists()


def test_refusal_names_the_flag_and_the_supported_invocations(monkeypatch, tmp_path):
    """The refusal tells the user what the flag does and where it works."""
    target = tmp_path / "report.txt"
    args = argparse.Namespace(
        plan_action="reset", cluster_action=None, output=str(target)
    )
    with pytest.raises(UsageError) as excinfo:
        plan_cmd.cmd_plan(args)
    message = excinfo.value.message
    assert "--output" in message
    assert "amussis plan --output FILE queue" in message
    assert "amussis plan --output FILE cluster export NAME" in message
    assert "amussis plan reset > file.txt" in message


def test_refusal_names_the_nested_cluster_action(monkeypatch, tmp_path):
    """`plan cluster create` is named as typed, not as `plan cluster`."""
    target = tmp_path / "report.txt"
    args = argparse.Namespace(
        plan_action="cluster", cluster_action="create", output=str(target)
    )
    with pytest.raises(UsageError) as excinfo:
        plan_cmd.cmd_plan(args)
    message = excinfo.value.message
    assert "`plan cluster create`" in message
    assert "amussis plan cluster create > file.txt" in message
    assert not target.exists()


def test_empty_output_is_refused_instead_of_ignored(monkeypatch, tmp_path, capsys):
    """`--output ""` is bad input, not "no output".

    An unset shell variable (`--output "$OUT"`) used to be absorbed as if the
    flag had never been passed.
    """
    args = argparse.Namespace(
        plan_action="queue", cluster_action=None, output=""
    )
    with pytest.raises(UsageError) as excinfo:
        plan_cmd.cmd_plan(args)
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--output" in excinfo.value.message
    assert capsys.readouterr().out == ""


def test_empty_output_is_refused_for_the_markdown_plan(monkeypatch, tmp_path, capsys):
    """The bare `plan --output ""` path refuses it the same way."""
    monkeypatch.setattr(
        plan_cmd,
        "command_runtime",
        lambda args: type("Ctx", (), {"state": {
            "issues": {},
            "last_scan": "2025-01-01",
        }, "config": {}})(),
    )
    args = type("Args", (), {"lang": None, "path": ".", "output": ""})()
    with pytest.raises(UsageError) as excinfo:
        plan_cmd.cmd_plan_output(args)
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--output" in excinfo.value.message
    assert capsys.readouterr().out == ""


def test_output_refuses_to_overwrite_an_existing_file(monkeypatch, tmp_path, capsys):
    """An existing target is a usage refusal, not a silent overwrite."""
    target = tmp_path / "report.txt"
    target.write_text("keep me", encoding="utf-8")
    monkeypatch.setitem(
        plan_cmd._PLAN_ACTION_HANDLERS, "queue", lambda args: print("REPORT LINE")
    )
    args = argparse.Namespace(
        plan_action="queue", cluster_action=None, output=str(target)
    )
    with pytest.raises(UsageError) as excinfo:
        plan_cmd.cmd_plan(args)
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "already exists" in excinfo.value.message
    assert target.read_text(encoding="utf-8") == "keep me"
    assert capsys.readouterr().out == ""


def test_plan_queue_writes_the_table_to_the_output_file(monkeypatch, tmp_path, capsys):
    """`plan --output FILE queue` writes the table and leaves stdout empty."""
    _write_scanned_project(tmp_path)
    target = tmp_path / "queue.txt"

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "--output", str(target), "queue"]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert target.exists()
    content = target.read_text(encoding="utf-8")
    assert "frontend ownership defect" in content
    assert "frontend ownership defect" not in captured.out
    assert "written to" in captured.err


def test_plan_queue_refuses_to_overwrite_an_existing_file(monkeypatch, tmp_path, capsys):
    """The refusal is exit 2, on stderr, and the old file survives."""
    _write_scanned_project(tmp_path)
    target = tmp_path / "queue.txt"
    target.write_text("keep me", encoding="utf-8")

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "--output", str(target), "queue"]
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert target.read_text(encoding="utf-8") == "keep me"
    assert captured.out == ""
    assert "already exists" in captured.err


def test_plan_show_writes_the_summary_to_the_output_file(monkeypatch, tmp_path, capsys):
    """`plan --output FILE show` writes the plan summary to the file."""
    _write_scanned_project(tmp_path)
    target = tmp_path / "summary.txt"

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "--output", str(target), "show"]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    content = target.read_text(encoding="utf-8")
    assert "Living Plan Status" in content
    assert "Living Plan Status" not in captured.out


def test_plan_cluster_export_writes_the_export_to_the_output_file(
    monkeypatch, tmp_path, capsys
):
    """`plan --output FILE cluster export NAME --format yaml` writes the YAML."""
    _write_scanned_project(tmp_path)
    target = tmp_path / "alpha.yaml"

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "--output", str(target), "cluster", "export", "alpha", "--format", "yaml"],
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    content = target.read_text(encoding="utf-8")
    assert "clusters:" in content
    assert "name: alpha" in content
    assert "clusters:" not in captured.out


def test_plan_mutation_subcommand_refuses_the_output_flag(monkeypatch, tmp_path, capsys):
    """A subcommand with no document refuses the flag instead of ignoring it."""
    _write_scanned_project(tmp_path)
    target = tmp_path / "reset.txt"

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "--output", str(target), "reset"]
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert not target.exists()
    assert captured.out == ""
    assert "--output" in captured.err


def test_trailing_output_flag_is_accepted_where_leading_is(monkeypatch, tmp_path, capsys):
    """``plan queue --output FILE`` must work, not only ``plan --output FILE queue``.

    Every subparser had its own ``--output`` before, so the trailing spelling —
    the one an operator writes when the flag is the last thing they remember to
    add — died on ``unrecognized arguments: --output FILE`` with exit 2 and a
    usage line, while the leading spelling of the identical command succeeded.
    The two positions are the same invocation to the person typing it.
    """
    _write_scanned_project(tmp_path)

    queue_target = tmp_path / "queue.txt"
    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "queue", "--output", str(queue_target)]
    )
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "frontend ownership defect" in queue_target.read_text(encoding="utf-8")
    assert "frontend ownership defect" not in captured.out

    show_target = tmp_path / "summary.txt"
    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "show", "--output", str(show_target)]
    )
    assert exit_code == 0
    assert "Living Plan Status" in show_target.read_text(encoding="utf-8")

    export_target = tmp_path / "alpha.yaml"
    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "cluster", "export", "alpha", "--format", "yaml",
         "--output", str(export_target)],
    )
    assert exit_code == 0
    content = export_target.read_text(encoding="utf-8")
    assert "clusters:" in content and "name: alpha" in content


def test_trailing_output_flag_is_refused_by_documentless_subcommands(
    monkeypatch, tmp_path, capsys
):
    """The flag is wired onto the document subcommands only, so the rest still refuse.

    Advertising ``--output`` on every plan subcommand would recreate the
    help/behaviour mismatch this fix removes: the parser would accept
    ``plan reset --output F`` and the command would then have nothing to write.
    """
    _write_scanned_project(tmp_path)
    target = tmp_path / "reset.txt"

    exit_code = _run_cli(monkeypatch, tmp_path, ["plan", "reset", "--output", str(target)])

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert not target.exists()
    assert captured.out == ""


def test_output_flag_parses_in_both_positions_for_the_same_subcommand(
    monkeypatch, tmp_path
) -> None:
    """One flag, two positions, one namespace value."""
    parser = create_parser()
    leading = parser.parse_args(["--lang", "rust", "plan", "--output", "A.txt", "queue"])
    trailing = parser.parse_args(["--lang", "rust", "plan", "queue", "--output", "A.txt"])
    assert leading.plan_action == trailing.plan_action == "queue"
    assert leading.output == trailing.output == "A.txt"


def test_the_parser_wires_output_onto_exactly_the_document_subcommands() -> None:
    """Drift guard: the parser's list and the dispatcher's list are one fact.

    ``cmd_plan`` decides who produces a document; the parser decides who can be
    *asked* to. If the two ever disagree, either a real artifact becomes
    unreachable from the command line, or the CLI accepts a flag the command
    then refuses — the exact defect this file pins.
    """
    from amussis.app.cli_support import parser_groups_plan_impl as impl

    assert set(impl._PLAN_OUTPUT_SUBCOMMANDS) == set(plan_cmd._PLAN_OUTPUT_ACTIONS)
    nested = {name for parent, name in impl._PLAN_OUTPUT_NESTED_SUBCOMMANDS}
    assert nested == set(plan_cmd._PLAN_OUTPUT_CLUSTER_ACTIONS)
    plan_parser = _subparser(create_parser(), "plan")
    plan_children = _subparsers_of(plan_parser)
    for name in impl._PLAN_OUTPUT_SUBCOMMANDS:
        assert name in plan_children, f"plan subcommand {name!r} no longer exists"
    for parent, name in impl._PLAN_OUTPUT_NESTED_SUBCOMMANDS:
        assert parent in plan_children, f"plan subcommand {parent!r} no longer exists"
        nested_parser = plan_children[parent]
        assert name in _subparsers_of(nested_parser), f"plan {parent} {name!r} no longer exists"
        assert any(
            "--output" in action.option_strings
            for action in _subparsers_of(nested_parser)[name]._actions
        )
    for name in impl._PLAN_OUTPUT_SUBCOMMANDS:
        assert any(
            "--output" in action.option_strings
            for action in plan_children[name]._actions
        ), f"plan {name!r} lost its trailing --output"


def test_plan_without_a_subcommand_still_writes_the_markdown_plan(
    monkeypatch, tmp_path, capsys
):
    """`plan --output FILE` writes the plan and keeps stdout empty.

    The file is the artifact, so this path follows the same channel contract
    `_write_report_to_file` freezes for every other plan subcommand: the
    confirmation, the config-staleness advisory, and the agent-plan block all
    ride stderr, and `plan --output F > /dev/null` leaves nothing behind.
    """
    _write_scanned_project(tmp_path)
    target = tmp_path / "plan.md"

    exit_code = _run_cli(monkeypatch, tmp_path, ["plan", "--output", str(target)])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert target.exists()
    assert target.read_text(encoding="utf-8").strip()
    assert "Plan written to" in captured.err
    assert captured.out == ""


def test_missing_pyyaml_fails_with_the_message_on_stderr(monkeypatch, tmp_path, capsys):
    """No PyYAML: exit 2, the hint on stderr, and nothing on stdout.

    The prose used to be printed to stdout and the command exited 0, so
    `amussis plan cluster export x --format yaml > x.yaml` wrote the error
    text into the YAML file and reported success.
    """
    _write_scanned_project(tmp_path)
    monkeypatch.setitem(sys.modules, "yaml", None)

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "cluster", "export", "alpha", "--format", "yaml"]
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert captured.out == ""
    assert "requires PyYAML" in captured.err
    assert "amussis[plan-yaml]" in captured.err


def test_missing_pyyaml_writes_no_output_file(monkeypatch, tmp_path, capsys):
    """The refusal happens before anything is written."""
    _write_scanned_project(tmp_path)
    monkeypatch.setitem(sys.modules, "yaml", None)
    target = tmp_path / "alpha.yaml"

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "--output", str(target), "cluster", "export", "alpha", "--format", "yaml"],
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert not target.exists()
    assert captured.out == ""
    assert "requires PyYAML" in captured.err


def test_missing_pyyaml_fails_the_cluster_import(monkeypatch, tmp_path, capsys):
    """The import path refuses the same way."""
    _write_scanned_project(tmp_path)
    monkeypatch.setitem(sys.modules, "yaml", None)
    source = tmp_path / "clusters.yaml"
    source.write_text("clusters: []\n", encoding="utf-8")

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "cluster", "import", str(source)]
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert captured.out == ""
    assert "requires PyYAML" in captured.err


def _plant_stale_triage(root: Path) -> None:
    """Give the scanned project a triage baseline so the open review issue
    reads as new-since-triage and the guardrail advisory fires."""
    plan_path = root / ".amussis" / "plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan.setdefault("epic_triage_meta", {})["triaged_ids"] = [
        "review::src/older.rs::already_triaged"
    ]
    plan_path.write_text(json.dumps(plan), encoding="utf-8")


def test_plan_queue_output_file_carries_no_triage_banner(
    monkeypatch, tmp_path, capsys
):
    """`plan --output FILE queue`: the stale-triage advisory is stderr prose,
    not artifact content. It used to print inside the captured buffer, so the
    file opened with the banner instead of the queue table."""
    _write_scanned_project(tmp_path)
    _plant_stale_triage(tmp_path)
    target = tmp_path / "queue.txt"

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "--output", str(target), "queue"]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "not yet triaged" in captured.err or "TRIAGE " in captured.err
    content = target.read_text(encoding="utf-8")
    assert "frontend ownership defect" in content
    assert "not yet triaged" not in content
    assert "staged triage runner" not in content
    assert "TRIAGE RECOMMENDED" not in content
    assert "TRIAGE PENDING" not in content
    assert "TRIAGE RECOVERY" not in content

def test_bare_plan_tail_names_pending_triage(monkeypatch, tmp_path, capsys):
    """Bare ``plan`` must name pending triage in its tail, after Next command."""
    _write_scanned_project(tmp_path)
    _plant_stale_triage(tmp_path)

    exit_code = _run_cli(monkeypatch, tmp_path, ["plan"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Next command:" in captured.out
    assert "\u00b7 triage:" in captured.out
    assert "since last triage" in captured.out
    assert "amussis plan triage" in captured.out
    assert captured.out.index("Next command:") < captured.out.index("\u00b7 triage:")


def test_plan_cluster_export_with_no_steps_writes_no_output_file(
    monkeypatch, tmp_path, capsys
):
    """`plan --output FILE cluster export EMPTY` is a refusal, not a file
    holding 'No steps to export.' behind exit 0."""
    _write_scanned_project(tmp_path)
    plan_path = tmp_path / ".amussis" / "plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan["clusters"]["empty"] = {"issue_ids": [], "description": "no steps"}
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    target = tmp_path / "empty.txt"

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "--output", str(target), "cluster", "export", "empty"],
    )

    captured = capsys.readouterr()
    assert exit_code == EXIT_USAGE
    assert not target.exists()
    assert captured.out == ""
    assert "no steps to export" in captured.err


def test_overwrite_refusal_guides_away_from_destructive_commands(
    monkeypatch, tmp_path
):
    """The overwrite refusal must not recommend destroying the plan.

    `amussis plan reset` does not remove the blocking output file at all —
    it discards the plan (ordering, clusters, annotations). Pointing a user
    at it from a file-collision message trades a filename problem for a data
    loss. The guidance belongs to the file itself: move it aside or pick
    another name with `--output`.
    """
    target = tmp_path / "plan.md"
    target.write_text("keep me", encoding="utf-8")
    monkeypatch.setattr(
        plan_cmd,
        "command_runtime",
        lambda args: type(
            "Ctx",
            (),
            {
                "state": {"issues": {}, "last_scan": "2026-01-01"},
                "config": {},
            },
        )(),
    )
    args = type("Args", (), {"lang": None, "path": ".", "output": str(target)})()

    with pytest.raises(UsageError) as excinfo:
        plan_cmd.cmd_plan_output(args)

    message = excinfo.value.message
    assert "already exists" in message
    assert "plan reset" not in message
    assert "--output" in message
    assert target.read_text(encoding="utf-8") == "keep me"
