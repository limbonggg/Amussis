"""Machine-trust contracts for the show surface.

Three distinct defects motivated this module:

* guide commands the narrative renderer emits were not themselves valid CLI
  invocations -- ``amussis show --status wontfix`` carries no pattern, so the
  exact command printed to the user exits 2 when pasted back;
* ``show --output`` on a zero-match query never wrote the file, and the
  zero-match ``query.json`` used a different schema than the match path, so a
  machine consumer hit ``KeyError`` exactly when the result set was empty;
* views that produce no payload silently accepted ``--output``: exit 0, prose
  on stdout, no file -- the caller cannot tell failure from success.

The emission inventory below calls the real emitter functions instead of
copying their literals, so a future emission edit that breaks the parser
contract fails here without any test edit.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from amussis.app.commands.show.scope import resolve_show_scope
from amussis.cli import create_parser
from amussis.intelligence.narrative._constants import DETECTOR_TOOLS
from amussis.intelligence.narrative.action_engine import _append_auto_fix_actions
from amussis.intelligence.narrative.action_engine_routing import (
    _append_debt_action,
    _append_refactor_actions,
    _append_reorganize_actions,
)
from amussis.intelligence.narrative.action_tools import compute_tools
from amussis.intelligence.narrative.reminders_rules_followup import (
    _review_queue_reminders,
    _stale_assessment_reminder,
)
from amussis.intelligence.narrative.reminders_rules_primary import (
    _ignore_suppression_reminder,
    _rescan_needed_reminder,
    _wontfix_debt_reminders,
    _zone_classification_reminder,
)
from amussis.intelligence.narrative.signals import compute_verification_step
from amussis.tests.commands.show.test_cmd_show import _scanned_fixture
from amussis.tests.commands.test_show_output_stderr import _run_cli

_BACKTICK_COMMAND = re.compile(r"`(amussis [^`\n]+)`")


@pytest.fixture(scope="module")
def parser():
    return create_parser()


def _parse(parser, command: str) -> None:
    argv = shlex.split(command)
    assert argv[0] == "amussis", command
    parsed = parser.parse_args(argv[1:])
    if argv[1] == "show":
        # ``pattern`` is ``nargs="?"``, so parse_args accepts a patternless
        # show invocation; the exit 2 comes from resolve_show_scope. Pin the
        # exact runtime gate or the pre-fix emission stays green here.
        resolve_show_scope(parsed)


def _commands_from(entries: list[dict]) -> list[str]:
    """Collect command fields plus backticked prose commands from payloads."""
    commands: list[str] = []
    for entry in entries:
        command = entry.get("command")
        if isinstance(command, str) and command.strip():
            commands.append(command)
        for key in ("message", "description"):
            text = entry.get(key)
            if isinstance(text, str):
                commands.extend(_BACKTICK_COMMAND.findall(text))
    return commands


def _impact_for(_detector: str, count: int) -> float:
    return float(count)


def _collect_emissions() -> dict[str, list[str]]:
    """Run every guide-command emission site the show surface renders."""
    collected: dict[str, list[str]] = {}
    all_counts = {detector: 1 for detector in DETECTOR_TOOLS}
    empty_state = {"work_items": {}}

    debt_actions: list[dict] = []
    _append_debt_action(debt_actions, {"overall_gap": 5.0})
    collected["debt_review action"] = _commands_from(debt_actions)

    reorganize: list[dict] = []
    _append_reorganize_actions(reorganize, all_counts, _impact_for)
    collected["reorganize actions"] = _commands_from(reorganize)

    refactor: list[dict] = []
    _append_refactor_actions(refactor, all_counts, _impact_for)
    collected["refactor actions"] = _commands_from(refactor)

    manual_fix: list[dict] = []
    _append_auto_fix_actions(manual_fix, all_counts, set(), _impact_for, empty_state)
    collected["auto_fix/manual_fix actions"] = _commands_from(manual_fix)

    tools = compute_tools(all_counts, empty_state, None, {})
    fixer_commands = [fixer["command"] for fixer in tools["fixers"]]
    collected["autofix tool inventory"] = fixer_commands
    collected["plan tool inventory"] = [tools["plan"]["command"]]

    wontfix_state = {
        "scan_history": [{} for _ in range(20)],
        "work_items": {
            "smells::a.py::old": {
                "status": "wontfix",
                "resolved_at": "2020-01-01T00:00:00+00:00",
            }
        },
    }
    wontfix_reminders = _wontfix_debt_reminders(
        wontfix_state, {"trend": "growing"}, "scan"
    )
    collected["wontfix debt reminders"] = _commands_from(wontfix_reminders)

    ignore_state = {"ignore_integrity": {"ignored": 10, "suppressed_pct": 0.0}}
    collected["ignore suppression reminder"] = _commands_from(
        _ignore_suppression_reminder(ignore_state)
    )

    zone_state = {"zone_distribution": {"production": 5, "test": 5}}
    collected["zone classification reminder"] = _commands_from(
        _zone_classification_reminder(zone_state)
    )

    collected["rescan reminder"] = _commands_from(_rescan_needed_reminder("autofix"))

    scoped = {
        "review::a.py::x": {"status": "open", "detector": "review", "detail": {}}
    }
    review_state = {"work_items": scoped, "subjective_assessments": {"naming_quality": {}}}
    review_reminders = _review_queue_reminders(review_state, scoped, "resolve", 85.0)
    collected["review queue reminders"] = _commands_from(review_reminders)

    stale_state = {
        "work_items": {},
        "subjective_assessments": {"naming_quality": {"needs_review_refresh": True}},
    }
    collected["stale assessment reminder"] = _commands_from(
        _stale_assessment_reminder(stale_state)
    )

    collected["verification step"] = [compute_verification_step(None)["command"]]
    return collected


@pytest.fixture(scope="module")
def emissions():
    return _collect_emissions()


class TestEmittedGuideCommandsParse:
    def test_inventory_is_non_empty(self, emissions):
        total = sum(len(commands) for commands in emissions.values())
        assert total >= 8, emissions

    def test_every_emitted_command_parses(self, parser, emissions):
        failures: list[str] = []
        for site, commands in emissions.items():
            for command in dict.fromkeys(commands):
                try:
                    _parse(parser, command)
                except SystemExit as exc:
                    failures.append(f"{site}: {command!r} exits {exc.code}")
        assert not failures, "\n".join(failures)


_PAYLOAD_KEYS = {"query", "status_filter", "total", "summary", "by_file"}


class TestZeroMatchOutputSchema:
    def test_zero_match_output_schema_matches_match_path(self, tmp_path):
        root, state_file = _scanned_fixture(tmp_path)
        match_file = tmp_path / "match.json"
        zero_file = tmp_path / "zero.json"
        query_file = root / ".amussis" / "query.json"

        match_run = _run_cli(
            root,
            tmp_path,
            "show",
            "*",
            "--state",
            str(state_file),
            "--output",
            str(match_file),
        )
        assert match_run.returncode == 0, match_run.stdout + match_run.stderr
        match_doc = json.loads(match_file.read_text(encoding="utf-8"))
        match_query_keys = set(json.loads(query_file.read_text(encoding="utf-8")))

        zero_run = _run_cli(
            root,
            tmp_path,
            "show",
            "*",
            "--status",
            "wontfix",
            "--state",
            str(state_file),
            "--output",
            str(zero_file),
        )
        assert zero_run.returncode == 0, zero_run.stdout + zero_run.stderr
        assert zero_file.exists(), zero_run.stdout + zero_run.stderr
        assert zero_run.stdout == ""

        zero_doc = json.loads(zero_file.read_text(encoding="utf-8"))
        zero_query_keys = set(json.loads(query_file.read_text(encoding="utf-8")))

        assert set(zero_doc) == set(match_doc)
        assert zero_query_keys == match_query_keys
        assert _PAYLOAD_KEYS <= set(zero_doc)
        assert zero_doc["total"] == 0


class TestPayloadlessViewsRejectOutput:
    @pytest.mark.parametrize(
        "pattern", ["concerns", "subjective", "subjective_review"]
    )
    def test_output_is_rejected_with_usage_error(self, tmp_path, pattern):
        root, state_file = _scanned_fixture(tmp_path)
        out_file = tmp_path / "out.json"

        result = _run_cli(
            root,
            tmp_path,
            "show",
            pattern,
            "--state",
            str(state_file),
            "--output",
            str(out_file),
        )

        assert result.returncode == 2, result.stdout + result.stderr
        assert not out_file.exists()
        assert result.stdout == ""
        assert "--output" in result.stderr

    def test_subjective_dimension_rejects_output(self, tmp_path):
        """A scored subjective dimension resolves to the subjective early-return view.

        With no ``dimension_scores`` entry the same name falls back to the
        clean-mechanical branch, so this fixture must seed a scored dimension
        to cover the ``is_subjective`` guard itself.
        """
        root, state_file = _scanned_fixture(tmp_path)
        state = json.loads(state_file.read_text(encoding="utf-8"))
        state["dimension_scores"] = {
            "Naming quality": {
                "score": 90.0,
                "detectors": {"subjective_assessment": {}},
            }
        }
        state_file.write_text(json.dumps(state), encoding="utf-8")
        out_file = tmp_path / "out.json"

        result = _run_cli(
            root,
            tmp_path,
            "show",
            "naming_quality",
            "--state",
            str(state_file),
            "--output",
            str(out_file),
        )

        assert result.returncode == 2, result.stdout + result.stderr
        assert not out_file.exists()
        assert result.stdout == ""
        assert "--output" in result.stderr


class TestCleanMechanicalDimensionOutput:
    """A clean mechanical dimension is a zero-match query, not a payloadless view."""

    def test_output_writes_the_zero_match_schema(self, tmp_path):
        root, state_file = _scanned_fixture(tmp_path)
        match_file = tmp_path / "match.json"
        dim_file = tmp_path / "dim.json"

        match_run = _run_cli(
            root,
            tmp_path,
            "show",
            "*",
            "--state",
            str(state_file),
            "--output",
            str(match_file),
        )
        assert match_run.returncode == 0, match_run.stdout + match_run.stderr
        match_keys = set(json.loads(match_file.read_text(encoding="utf-8")))

        dim_run = _run_cli(
            root,
            tmp_path,
            "show",
            "security",
            "--state",
            str(state_file),
            "--output",
            str(dim_file),
        )
        assert dim_run.returncode == 0, dim_run.stdout + dim_run.stderr
        assert dim_run.stdout == ""
        assert dim_file.exists()
        dim_doc = json.loads(dim_file.read_text(encoding="utf-8"))
        assert set(dim_doc) == match_keys
        assert dim_doc["total"] == 0

    def test_terminal_path_still_renders_the_clean_panel(self, tmp_path):
        root, state_file = _scanned_fixture(tmp_path)

        result = _run_cli(
            root, tmp_path, "show", "security", "--state", str(state_file)
        )

        assert result.returncode == 0, result.stdout + result.stderr
        assert "No open issues for Security" in result.stdout
