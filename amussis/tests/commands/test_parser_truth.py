"""Parser truth: the printed help and epilogs must describe the parser.

Wave 65 (lane 4, CLI/UX surfaces) found three parser/help mismatches:

* ``plan repair-state`` printed ``--state`` in its epilog, but only the parent
  ``plan`` parser defined the flag -- the documented command exited 2 with
  "unrecognized arguments: --state …";
* ``--stage-timeout-seconds`` claimed "codex only", while the rovodev runner
  honours the same value (``rovodev_pipeline.run_rovodev_pipeline`` forwards
  the namespace to ``orchestrator_codex_pipeline.run_codex_pipeline``, which
  reads ``args.stage_timeout_seconds``);
* ``--lang`` is documented on the top-level parser but only parsed BEFORE the
  subcommand, so the spelling a reader of the global help would write --
  ``amussis scan --lang python`` -- was rejected with exit 2.

Wave 66 (lane 9, DX & CLI validation) added two more families to the same rule:

* numeric flags declared ``type=int`` accepted zero and negative values and
  handed them straight to the renderers, so ``detect unused --top 0`` printed a
  confident header above an empty table and ``--top -1`` silently dropped the
  last group -- a wrong number producing wrong output no error ever names;
* ``suppress --attest`` documented a keyword rule its own enforcement did not
  implement, and the two scope levers that gate on an attestation (``exclude``,
  ``zone set``) exposed no ``--attest`` flag at all, so the requirement was
  undiscoverable from the help.

Every check below parses with the real parser (``amussis.cli.create_parser``)
and reads the help/epilog an operator actually sees; nothing here re-implements
a parse path.
"""

from __future__ import annotations

import argparse
import ast
import inspect
import re
import shlex
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from amussis.app.cli_support.arg_types import non_negative_int, positive_int
from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
    attestation_requirement_help,
    validate_attestation,
)
from amussis.app.commands.helpers.lang import LangResolutionError, resolve_lang
from amussis.base.exception_sets import EXIT_USAGE
from amussis.cli import create_parser


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _subparser_choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    """Map every registered subcommand name to its parser."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    raise AssertionError("parser registers no subcommands")


def _subparser(parser: argparse.ArgumentParser, *path: str) -> argparse.ArgumentParser:
    """Walk down the subcommand chain, e.g. ``_subparser(p, "plan", "triage")``."""
    current = parser
    for name in path:
        current = _subparser_choices(current)[name]
    return current


def _option_action(parser: argparse.ArgumentParser, option: str) -> argparse.Action:
    for action in parser._actions:
        if option in action.option_strings:
            return action
    raise AssertionError(f"{parser.prog} does not define {option}")


def _epilog_examples(parser: argparse.ArgumentParser, prefix: str) -> list[str]:
    """The example command lines an epilog prints for *prefix*.

    A printed example is what an operator copies, so a line continued with a
    trailing backslash is ONE command: the continuations are joined and the
    backslashes dropped before the caller sees it. Without this, the parse test
    would exercise a truncated command that happens to parse and call it proof.
    """
    lines = (parser.epilog or "").splitlines()
    examples: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line.startswith(prefix):
            continue
        while line.endswith("\\") and index < len(lines):
            line = line[: -1].rstrip() + " " + lines[index].strip()
            index += 1
        examples.append(line)
    return examples


def _reads_stage_timeout(module) -> bool:
    """True when *module* reads ``args.stage_timeout_seconds``."""
    tree = ast.parse(inspect.getsource(module))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) > 1
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "args"
            and isinstance(node.args[1], ast.Constant)
            and node.args[1].value == "stage_timeout_seconds"
        ):
            return True
    return False


# ---------------------------------------------------------------------------
# `plan repair-state --state` (the epilog must work as printed)
# ---------------------------------------------------------------------------


def test_repair_state_epilog_examples_parse_as_printed() -> None:
    """Every printed example must survive the real parser.

    The epilog advertised ``amussis plan repair-state --state <file>``
    while the flag existed only on the parent ``plan`` parser, so the command
    an operator copied out of the help exited 2.
    """
    parser = create_parser()
    examples = _epilog_examples(
        _subparser(parser, "plan", "repair-state"), "amussis plan repair-state"
    )
    assert examples, "the repair-state epilog prints no examples"

    for example in examples:
        argv = shlex.split(example)
        assert argv[0] == "amussis"
        args = parser.parse_args(argv[1:])
        assert args.command == "plan"
        assert args.plan_action == "repair-state"
        if "--state" in argv:
            assert args.state == argv[argv.index("--state") + 1]


def test_repair_state_state_flag_reaches_the_namespace_in_both_positions() -> None:
    """``--state`` means the same thing before and after the subcommand."""
    parser = create_parser()

    after = parser.parse_args(["plan", "repair-state", "--state", "state.json"])
    before = parser.parse_args(["plan", "--state", "state.json", "repair-state"])

    assert after.state == "state.json"
    assert before.state == "state.json"
    assert after.plan_action == before.plan_action == "repair-state"


def test_repair_state_without_state_keeps_the_default() -> None:
    args = create_parser().parse_args(["plan", "repair-state"])
    assert args.state is None


# ---------------------------------------------------------------------------
# `show --help` examples (the copied command must run, not exit 2)
# ---------------------------------------------------------------------------


def test_show_epilog_examples_run_as_printed(tmp_path: Path) -> None:
    """Every example the show epilog prints must run as printed.

    The epilog advertised ``amussis show --status all`` while ``show`` refuses
    a missing pattern with exit 2, so the command an operator copied out of
    the help never ran.  The state sits at the resolved default path
    (``state-python.json``) so each example runs verbatim -- no test-only
    ``--state`` argument that would hide the same defect in the next example.
    """
    from amussis.tests.commands.show.test_cmd_show import _cli_env, _scanned_fixture

    parser = create_parser()
    examples = _epilog_examples(_subparser(parser, "show"), "amussis show")
    assert examples, "the show epilog prints no examples"

    root, state_file = _scanned_fixture(tmp_path)
    state_file.rename(state_file.parent / "state-python.json")

    for example in examples:
        argv = shlex.split(example)
        assert argv[0] == "amussis"
        parser.parse_args(argv[1:])
        result = subprocess.run(
            [sys.executable, "-B", "-m", "amussis", *argv[1:]],
            cwd=root,
            env=_cli_env(root, tmp_path),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, f"{example}\n{result.stdout}{result.stderr}"


# ---------------------------------------------------------------------------
# `scan --lang` (the flag must work in the position the help implies)
# ---------------------------------------------------------------------------


def test_scan_accepts_lang_after_the_subcommand(tmp_path: Path) -> None:
    args = create_parser().parse_args(
        ["scan", "--lang", "python", "--path", str(tmp_path)]
    )
    assert args.command == "scan"
    assert args.lang == "python"
    assert args.path == str(tmp_path)


def test_scan_lang_before_the_subcommand_survives_the_subparser(tmp_path: Path) -> None:
    """The subparser copy must not overwrite the global value with its default."""
    args = create_parser().parse_args(
        ["--lang", "python", "scan", "--path", str(tmp_path)]
    )
    assert args.lang == "python"


def test_scan_lang_is_optional() -> None:
    args = create_parser().parse_args(["scan"])
    assert args.lang is None


def test_scan_lang_uses_the_global_option_dest_and_help() -> None:
    """One option, one description: the two copies must not drift."""
    parser = create_parser()

    global_action = _option_action(parser, "--lang")
    scan_action = _option_action(_subparser(parser, "scan"), "--lang")

    assert global_action.dest == scan_action.dest == "lang"
    assert global_action.help == scan_action.help
    assert "Language to scan" in scan_action.help


def test_scan_lang_given_twice_keeps_one_meaning(tmp_path: Path) -> None:
    """Both spellings are the same flag, so the last one simply wins."""
    parser = create_parser()

    args = parser.parse_args(
        ["--lang", "python", "scan", "--lang", "typescript", "--path", str(tmp_path)]
    )
    assert args.lang == "typescript"

    scan_action = _option_action(_subparser(parser, "scan"), "--lang")
    global_action = _option_action(parser, "--lang")
    assert scan_action.dest == global_action.dest


def test_scan_lang_reaches_the_same_language_validation(tmp_path: Path) -> None:
    """Both spellings land in the namespace field the scan command reads."""
    parser = create_parser()

    for argv in (
        ["--lang", "klingon", "scan", "--path", str(tmp_path)],
        ["scan", "--lang", "klingon", "--path", str(tmp_path)],
    ):
        args = parser.parse_args(argv)
        with pytest.raises(LangResolutionError) as excinfo:
            resolve_lang(args)
        assert excinfo.value.exit_code == EXIT_USAGE
        assert "Unknown language" in excinfo.value.message


# ---------------------------------------------------------------------------
# `--stage-timeout-seconds` (the help must name the runners that honour it)
# ---------------------------------------------------------------------------


def test_stage_timeout_help_names_the_runners_that_honour_it() -> None:
    """``codex`` and ``rovodev`` honour the flag; ``claude`` ignores it."""
    help_text = _option_action(
        _subparser(create_parser(), "plan", "triage"), "--stage-timeout-seconds"
    ).help or ""

    assert "codex" in help_text
    assert "rovodev" in help_text
    assert "claude" in help_text
    assert "codex only" not in help_text


def test_the_codex_pipeline_reads_the_timeout_the_parser_produced(
    monkeypatch,
) -> None:
    """The parsed value is the value the codex pipeline runs with."""
    from amussis.app.commands.plan.triage import workflow as triage_workflow_mod
    from amussis.app.runners.triage import orchestrator_codex_pipeline as codex_pipeline_mod

    args = create_parser().parse_args(
        [
            "plan",
            "triage",
            "--run-stages",
            "--runner",
            "codex",
            "--stage-timeout-seconds",
            "60",
        ]
    )
    assert args.stage_timeout_seconds == 60

    captured: dict[str, int] = {}

    def fake_pipeline(pipeline_args, *, stages_to_run, services=None):  # noqa: ARG001
        captured["timeout"] = pipeline_args.stage_timeout_seconds

    monkeypatch.setattr(triage_workflow_mod, "run_codex_pipeline", fake_pipeline)
    triage_workflow_mod._run_staged_runner(args, services=MagicMock())

    assert captured["timeout"] == 60
    # The pipeline body is what turns the namespace value into the subprocess
    # timeout, so the help text's claim needs the read to still be there.
    assert _reads_stage_timeout(codex_pipeline_mod)


def test_the_rovodev_pipeline_forwards_the_parsed_timeout(monkeypatch) -> None:
    """Rovo Dev honours the same flag: it drives the codex pipeline body."""
    from amussis.app.runners.triage import orchestrator_codex_pipeline as codex_pipeline_mod
    from amussis.app.runners.triage import rovodev_pipeline as rovodev_pipeline_mod

    args = create_parser().parse_args(
        [
            "plan",
            "triage",
            "--run-stages",
            "--runner",
            "rovodev",
            "--stage-timeout-seconds",
            "60",
        ]
    )
    assert args.stage_timeout_seconds == 60

    captured: dict[str, int] = {}

    def fake_pipeline(pipeline_args, *, stages_to_run, services=None):  # noqa: ARG001
        captured["timeout"] = pipeline_args.stage_timeout_seconds

    monkeypatch.setattr(codex_pipeline_mod, "run_codex_pipeline", fake_pipeline)
    rovodev_pipeline_mod.run_rovodev_pipeline(
        args, stages_to_run=["observe"], services=MagicMock()
    )

    assert captured["timeout"] == 60


def test_the_claude_runner_never_reads_the_stage_timeout() -> None:
    """The claude runner prints instructions; it runs no subprocess to time out."""
    from amussis.app.runners.triage import orchestrator_claude

    assert not _reads_stage_timeout(orchestrator_claude)


# ---------------------------------------------------------------------------
# numeric flag bounds (Wave 66 lane 9, DX-N3)
# ---------------------------------------------------------------------------

# (parser path, argv prefix, flag, floor).  The floor is the smallest value the
# flag accepts, which is what ZERO means for it: `tree --min-loc 0` ("hide
# nothing") and `plan queue --top 0` / `plan commit-log history --top 0`
# ("all") are documented settings, while a depth, a count or a top-N of zero
# asks for fewer than one item -- and every renderer reads that as something
# other than "nothing".
_BOUNDED_NUMERIC_FLAGS = [
    pytest.param(("tree",), ["tree"], "--depth", 1, id="tree-depth"),
    pytest.param(("tree",), ["tree"], "--min-loc", 0, id="tree-min-loc"),
    pytest.param(("show",), ["show", "unused"], "--top", 1, id="show-top"),
    pytest.param(("backlog",), ["backlog"], "--count", 1, id="backlog-count"),
    pytest.param(("detect",), ["detect", "unused"], "--top", 1, id="detect-top"),
    pytest.param(("plan", "queue"), ["plan", "queue"], "--top", 0, id="plan-queue-top"),
    pytest.param(
        ("plan", "commit-log", "history"),
        ["plan", "commit-log", "history"],
        "--top",
        0,
        id="commit-log-history-top",
    ),
    # ``plan skip --review-after`` has a floor of 1 too, but it is refused in
    # the handler (``plan/override/skip.py``) rather than by a parser
    # validator, and is pinned in ``tests/commands/plan/test_skip_help_and_gate.py``.
    # This table only covers flags whose parser declaration lives here.
]


@pytest.mark.parametrize("path,argv,flag,floor", _BOUNDED_NUMERIC_FLAGS)
def test_bounded_numeric_flag_uses_the_shared_validator(
    path: tuple[str, ...], argv: list[str], flag: str, floor: int
) -> None:
    """One validator per bound, imported from the leaf -- not a per-file copy.

    Before Wave 66 these were plain ``type=int``, so the refusal never happened:
    ``detect unused --top 0`` printed ``Unused symbols: 1098`` above an empty
    table, ``--top -1`` dropped the last file group, and ``plan queue --top -1``
    was byte-identical to ``--top 0``.  A wrong number produced confident wrong
    output instead of an error, which no amount of handler-side checking undoes.
    """
    action = _option_action(_subparser(create_parser(), *path), flag)
    assert action.type is (positive_int if floor == 1 else non_negative_int)


@pytest.mark.parametrize("path,argv,flag,floor", _BOUNDED_NUMERIC_FLAGS)
def test_bounded_numeric_flag_refuses_below_its_floor(
    path: tuple[str, ...], argv: list[str], flag: str, floor: int, capsys
) -> None:
    """Below the floor is a usage error: exit 2, reason on stderr."""
    parser = create_parser()
    for value in (floor - 1, -5):
        with pytest.raises(SystemExit) as excinfo:
            parser.parse_args([*argv, flag, str(value)])
        assert excinfo.value.code == EXIT_USAGE
        assert f"must be >= {floor}, got {value}" in capsys.readouterr().err


@pytest.mark.parametrize("path,argv,flag,floor", _BOUNDED_NUMERIC_FLAGS)
def test_bounded_numeric_flag_accepts_its_floor(
    path: tuple[str, ...], argv: list[str], flag: str, floor: int
) -> None:
    """The floor is a real setting, so it must still parse."""
    args = create_parser().parse_args([*argv, flag, str(floor)])
    assert getattr(args, flag.lstrip("-").replace("-", "_")) == floor


@pytest.mark.parametrize("path,argv,flag,floor", _BOUNDED_NUMERIC_FLAGS)
def test_bounded_numeric_flag_names_the_value_not_the_function(
    path: tuple[str, ...], argv: list[str], flag: str, floor: int, capsys
) -> None:
    """A non-integer must not print the validator's own name.

    Letting ``int()``'s ``ValueError`` escape makes argparse print
    ``invalid positive_int value: 'banana'`` -- the function's name, which
    tells the operator nothing.  ``ArgumentTypeError`` is the hook argparse
    formats as ``argument --depth: expected an integer, got 'banana'``.
    """
    del floor  # both validators share the wording
    with pytest.raises(SystemExit) as excinfo:
        create_parser().parse_args([*argv, flag, "banana"])
    assert excinfo.value.code == EXIT_USAGE
    err = capsys.readouterr().err
    assert "expected an integer, got 'banana'" in err
    assert "invalid positive_int" not in err
    assert "invalid non_negative_int" not in err


# ---------------------------------------------------------------------------
# attestation help vs attestation enforcement (Wave 66 lane 9, DX-M8)
# ---------------------------------------------------------------------------

_ATTESTED_COMMANDS = [
    pytest.param(("suppress",), ["suppress", "some/pattern.py"], id="suppress"),
    pytest.param(("exclude",), ["exclude", "some/pattern.py"], id="exclude"),
    pytest.param(("zone", "set"), ["zone", "set", "a.py", "test"], id="zone-set"),
    # Conditional like `zone set`: the flags are accepted on `config set`
    # generally, but only the operator-scope lever keys are gated behind them.
    pytest.param(
        ("config", "set"), ["config", "set", "exclude", "some/pattern.py"], id="config-set"
    ),
]

_EXAMPLE_RE = re.compile(r'--attest "(.+?)"')


def _attest_help(parser_path: tuple[str, ...]) -> str:
    """The collapsed ``--attest`` help an operator actually reads."""
    help_text = (
        _option_action(_subparser(create_parser(), *parser_path), "--attest").help or ""
    )
    return " ".join(help_text.split())


def _attestation_example(help_text: str) -> str:
    match = _EXAMPLE_RE.search(help_text)
    assert match, f"the help prints no copy-pasteable example: {help_text!r}"
    return match.group(1)


@pytest.mark.parametrize("path,argv", _ATTESTED_COMMANDS)
def test_attest_help_states_the_phrases_enforcement_checks(
    path: tuple[str, ...], argv: list[str]
) -> None:
    """Drift guard: the help sentence is the enforcing constants' own text.

    ``suppress --attest`` documented "Must include BOTH keywords 'I have
    actually' and 'not gaming'" while the gate accepted 'not gaming' plus
    EITHER 'i have actually' OR 'reviewed'.  The wording an operator has to hit
    is not guessable from a failure -- trial and error cannot distinguish a
    missing phrase from a phrase the help never mentioned -- so the only honest
    source for the help is the same constant the check compares against.
    """
    requirement = attestation_requirement_help(
        JUDGMENT_ATTESTATION_PHRASES, JUDGMENT_ATTESTATION_ALTERNATIVES
    )
    help_text = _attest_help(path)
    assert " ".join(requirement.split()) in help_text
    assert "BOTH" not in help_text, "the stale 'BOTH keywords' wording is back"


@pytest.mark.parametrize("path,argv", _ATTESTED_COMMANDS)
def test_attest_example_is_accepted_by_the_gate_it_triggers(
    path: tuple[str, ...], argv: list[str]
) -> None:
    """The example the help prints must satisfy the gate it documents."""
    assert validate_attestation(
        _attestation_example(_attest_help(path)),
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    )


@pytest.mark.parametrize("path,argv", _ATTESTED_COMMANDS)
def test_attest_flag_lands_in_the_field_the_gate_reads(
    path: tuple[str, ...], argv: list[str]
) -> None:
    args = create_parser().parse_args([*argv, "--attest", "x"])
    assert args.attest == "x"


def test_zone_attest_help_scopes_the_requirement_to_the_gated_zones() -> None:
    """Zone gating is conditional, so the help must not read as unconditional.

    ``zone set <file> production`` and ``zone clear`` take no attestation at
    all -- ``zone.py`` gates on ``zone_removes_findings``, not on the
    denominator. The help has to enumerate the *same* set the gate checks, so
    it is recomputed here straight from ``ZONE_POLICIES``: pointing the parser
    back at ``EXCLUDED_ZONE_VALUES`` (the narrower, denominator-shaped list)
    would drop ``script`` from the help while the gate still demanded an
    attestation for it, and this fails. Nothing is spelled out, so the list
    cannot rot; it is joined ``sorted`` because it is a set and unsorted
    iteration would vary with ``PYTHONHASHSEED``.
    """
    from amussis.engine.contracts.zones import (
        ZONE_POLICIES,
        Zone,
        zone_removes_findings,
    )

    gated = sorted(z.value for z in ZONE_POLICIES if zone_removes_findings(z))
    help_text = _attest_help(("zone", "set"))
    assert "Required when the zone removes findings from any detector or excludes the file from scoring" in help_text
    assert ", ".join(gated) in help_text
    # The baseline zone is never gated: the help must not imply it is.
    assert Zone.PRODUCTION.value not in gated


@pytest.mark.parametrize("path", [("zone", "clear"), ("zone", "show")])
def test_ungated_zone_subcommands_offer_no_attestation(path: tuple[str, ...]) -> None:
    """A flag with no gate behind it is worse than no flag: it lies silently."""
    actions = _subparser(create_parser(), *path)._actions
    assert not any("--attest" in action.option_strings for action in actions)


def test_config_set_attest_help_scopes_the_requirement_to_the_gated_levers() -> None:
    """Three operator-scope keys are gated, so the help must name exactly those.

    ``config set`` writes a dozen keys that change nothing about scope. An
    unconditional requirement would send every operator hunting for a flag the
    handler never consults, while a copy that lists fewer keys than
    ``_OPERATOR_LEVER_GATES`` hides a gate behind prose. The list therefore comes
    from ``ATTESTED_OPERATOR_LEVER_KEYS`` -- the same set the handler's table
    covers, pinned by ``test_config_cmd.py`` -- and the refused keys must not
    appear: ``--attest`` is no route past a refusal.
    """
    from amussis.base.config.operator import ATTESTED_OPERATOR_LEVER_KEYS

    help_text = _attest_help(("config", "set"))
    assert "Required when KEY is an operator scope lever" in help_text
    assert ", ".join(sorted(ATTESTED_OPERATOR_LEVER_KEYS)) in help_text
    assert "applies to every project this user scans" in help_text
    for refused in ("trust_plugins", "trusted_plugins"):
        assert refused not in help_text, (
            f"the help offers --attest for {refused}, which config set refuses"
        )


def test_config_set_attest_from_lands_in_the_field_the_gate_reads() -> None:
    """`--attest-from` is spelled with a dash; argparse must deliver `attest_from`."""
    args = create_parser().parse_args(
        ["config", "set", "exclude", "src/*.py", "--attest-from", "note.txt"]
    )
    assert args.attest_from == "note.txt"
    assert args.attest is None


def test_config_migrate_help_names_every_refused_key() -> None:
    """The help must name all refused keys, not a stale five-key subset.

    ``config set`` names its own gates from ``ATTESTED_OPERATOR_LEVER_KEYS``;
    ``migrate`` must do the same with ``MIGRATION_REFUSED_KEYS`` (the whole
    operator scope), or an operator reads a list shorter than the behaviour.
    """
    from amussis.base.config.operator import MIGRATION_REFUSED_KEYS

    description = _subparser(create_parser(), "config", "migrate").description
    assert isinstance(description, str)
    assert len(MIGRATION_REFUSED_KEYS) == 11
    assert ", ".join(sorted(MIGRATION_REFUSED_KEYS)) in description
    for remedy in (
        "amussis plugins trust",
        "amussis exclude",
        "amussis suppress",
        "amussis zone set",
        "amussis config set <key> --attest",
    ):
        assert remedy in description


@pytest.mark.parametrize("path", [("config", "unset"), ("config", "show"), ("config", "migrate")])
def test_other_config_verbs_offer_no_attestation(path: tuple[str, ...]) -> None:
    """`unset` resets to a default, `show` and `migrate` write no lever.

    Unsetting `exclude` can only narrow the operator's own scope back, so a gate
    there would block a restoration, not a lever.
    """
    actions = _subparser(create_parser(), *path)._actions
    assert not any(
        "--attest" in action.option_strings for action in actions
    ), f"{path} offers --attest with no gate behind it"
