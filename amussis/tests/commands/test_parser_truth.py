"""Parser truth: the printed help and epilogs must describe the parser.

Three parser/help mismatches:

* ``plan repair-state`` printed ``--state`` in its epilog, but only the parent
  ``plan`` parser defined the flag -- the documented command exited 2 with
  "unrecognized arguments: --state …";
* ``--lang`` is documented on the top-level parser but only parsed BEFORE the
  subcommand, so the spelling a reader of the global help would write --
  ``amussis scan --lang python`` -- was rejected with exit 2.

Two more families join the same rule:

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
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.app.cli_support.arg_types import non_negative_int, positive_int
from amussis.app.cli_support.output_options import normalize_output_options
from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.app.commands.helpers.lang import LangResolutionError, resolve_lang
from amussis.base.exception_sets import EXIT_USAGE
from amussis.base.tool_execution_policy import KNOWN_TOOL_CAPABILITIES
from amussis.cli import create_parser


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


def _plan_parsers() -> list[tuple[tuple[str, ...], argparse.ArgumentParser]]:
    """Every parser below ``plan`` with its subcommand path, depth first."""
    found: list[tuple[tuple[str, ...], argparse.ArgumentParser]] = []

    def walk(parser: argparse.ArgumentParser, path: tuple[str, ...]) -> None:
        for action in parser._actions:
            if not isinstance(action, argparse._SubParsersAction):
                continue
            for name, child in action.choices.items():
                child_path = (*path, name)
                found.append((child_path, child))
                walk(child, child_path)

    walk(_subparser(create_parser(), "plan"), ())
    return found


def _plan_leaf_paths() -> set[tuple[str, ...]]:
    return {
        path
        for path, parser in _plan_parsers()
        if not any(
            isinstance(action, argparse._SubParsersAction)
            for action in parser._actions
        )
    }


# Minimal valid argv for every leaf action under ``plan``. The drift guard
# below fails when a new plan action is added without a case here.
_PLAN_ACTION_ARGV: dict[tuple[str, ...], list[str]] = {
    ("show",): ["plan", "show"],
    ("queue",): ["plan", "queue"],
    ("reset",): ["plan", "reset"],
    ("promote",): ["plan", "promote", "security", "top"],
    ("reorder",): ["plan", "reorder", "security", "top"],
    ("describe",): ["plan", "describe", "security", "text"],
    ("note",): ["plan", "note", "security", "text"],
    ("skip",): ["plan", "skip", "security"],
    ("unskip",): ["plan", "unskip", "security"],
    ("protect",): ["plan", "protect", "security"],
    ("unprotect",): ["plan", "unprotect", "security"],
    ("backlog",): ["plan", "backlog", "security"],
    ("reopen",): ["plan", "reopen", "security"],
    ("resolve",): ["plan", "resolve", "security"],
    ("focus",): ["plan", "focus"],
    ("triage",): ["plan", "triage"],
    ("scan-gate",): ["plan", "scan-gate"],
    ("repair-state",): ["plan", "repair-state"],
    ("apply",): ["plan", "apply", "payload.json"],
    ("schema",): ["plan", "schema"],
    ("cluster", "create"): ["plan", "cluster", "create", "alpha"],
    ("cluster", "add"): ["plan", "cluster", "add", "alpha", "security"],
    ("cluster", "remove"): ["plan", "cluster", "remove", "alpha", "security"],
    ("cluster", "delete"): ["plan", "cluster", "delete", "alpha"],
    ("cluster", "reorder"): ["plan", "cluster", "reorder", "alpha", "top"],
    ("cluster", "show"): ["plan", "cluster", "show", "alpha"],
    ("cluster", "list"): ["plan", "cluster", "list"],
    ("cluster", "merge"): ["plan", "cluster", "merge", "alpha", "beta"],
    ("cluster", "update"): ["plan", "cluster", "update", "alpha"],
    ("cluster", "export"): ["plan", "cluster", "export", "alpha"],
    ("cluster", "import"): ["plan", "cluster", "import", "clusters.yaml"],
    ("commit-log", "record"): ["plan", "commit-log", "record"],
    ("commit-log", "history"): ["plan", "commit-log", "history"],
    ("commit-log", "pr"): ["plan", "commit-log", "pr"],
    ("policy", "add"): ["plan", "policy", "add", "rule"],
    ("policy", "remove"): ["plan", "policy", "remove", "1"],
}


def test_plan_state_inventory_covers_every_leaf_action() -> None:
    """A new plan action cannot be added without a ``--state`` parse case."""
    assert _plan_leaf_paths() == set(_PLAN_ACTION_ARGV)


def test_every_plan_subparser_carries_the_suppress_state_copy() -> None:
    """One flag, one description, and no subparser default can clobber it."""
    parser = create_parser()
    parent = _option_action(_subparser(parser, "plan"), "--state")
    assert parent.default is None
    for path, subparser in _plan_parsers():
        action = _option_action(subparser, "--state")
        assert action.dest == parent.dest == "state", path
        assert action.default == argparse.SUPPRESS, path
        assert action.help == parent.help, path


@pytest.mark.parametrize(
    "argv",
    list(_PLAN_ACTION_ARGV.values()),
    ids=["-".join(path) for path in _PLAN_ACTION_ARGV],
)
def test_every_plan_action_parses_state_in_both_positions(argv: list[str]) -> None:
    """``--state`` before and after the action produce the same namespace."""
    parser = create_parser()
    leading = parser.parse_args(["plan", "--state", "state.json", *argv[1:]])
    trailing = parser.parse_args([*argv, "--state", "state.json"])

    assert leading.state == trailing.state == "state.json"
    assert vars(leading) == vars(trailing)
    assert parser.parse_args(argv).state is None


def test_plan_state_accepts_intermediate_position() -> None:
    """A nested group parser accepts --state before its leaf verb too."""
    args = create_parser().parse_args(
        ["plan", "cluster", "--state", "mid.json", "create", "alpha"]
    )
    assert args.state == "mid.json"


def test_plan_state_given_twice_keeps_one_meaning() -> None:
    """Both spellings are the same flag, so the last one simply wins."""
    args = create_parser().parse_args(
        [
            "plan", "--state", "before.json", "cluster", "create", "alpha",
            "--state", "after.json",
        ]
    )
    assert args.state == "after.json"


def test_show_epilog_examples_run_as_printed(tmp_path: Path) -> None:
    """Every example the show epilog prints must run as printed.

    The epilog advertised ``amussis show --status all`` while ``show`` refuses
    a missing pattern with exit 2, so the command an operator copied out of
    the help never ran.  The state sits at the resolved default path
    (``state-python.json``) so each example runs verbatim -- no test-only
    ``--state`` argument that would hide the same defect in the next example.
    """
    from amussis.tests._cli_harness import cli_env
    from amussis.tests.commands._cli_test_support import _scanned_fixture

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
            env=cli_env(root, tmp_path),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, f"{example}\n{result.stdout}{result.stderr}"


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["show", "--json"], id="json-flag"),
        pytest.param(["show", "--format", "json"], id="format-json"),
    ],
)
def test_show_json_spellings_reach_the_json_namespace(argv: list[str]) -> None:
    """Both JSON spellings land in the fields ``cmd_show``/the funnel read.

    ``--json`` is only an alias: without normalization it would leave
    ``format="terminal"`` behind, and a reader of either field alone would
    answer with prose.  Normalizing (as ``cli.main`` does before dispatch)
    must make the two spellings indistinguishable.
    """
    args = create_parser().parse_args(argv)
    normalize_output_options(args)

    assert args.format == "json"
    assert args.json is True


def test_show_defaults_to_terminal_output() -> None:
    """No output flag keeps the terminal surface exactly as it was."""
    args = create_parser().parse_args(["show", "src/a.py"])
    normalize_output_options(args)

    assert args.format == "terminal"
    assert args.json is False


def test_show_format_choices_are_terminal_and_json() -> None:
    """``show`` publishes no markdown form, so the choices must not offer one."""
    show_parser = _subparser(create_parser(), "show")

    format_action = _option_action(show_parser, "--format")
    assert format_action.choices == ("terminal", "json")
    json_action = _option_action(show_parser, "--json")
    assert json_action.dest == "json"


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


def test_global_options_are_accepted_after_any_subcommand() -> None:
    """The global flags mean the same before and after the command.

    Only ``scan`` (and the trust levers on a few commands) carried a second
    copy, so ``status --lang python`` exited 2 with an empty "unrecognized
    arguments:" while ``scan --lang python`` worked.
    """
    parser = create_parser()

    cases = [
        (["status", "--lang", "python"], "lang", "python"),
        (["scan", "--lang", "python"], "lang", "python"),
        (["next", "--exclude", "vendor"], "exclude", ["vendor"]),
        (["status", "--log-level", "debug"], "log_level", "debug"),
        (["status", "--trust-plugins"], "trust_plugins", True),
        (["status", "--untrusted-project"], "untrusted_project", True),
        (
            ["status", "--allow-tool-execution", "network"],
            "allow_tool_execution",
            ["network"],
        ),
    ]
    for argv, attribute, expected in cases:
        args = parser.parse_args(argv)
        assert getattr(args, attribute) == expected, argv


def test_non_repeatable_global_options_keep_pre_command_values() -> None:
    """The SUPPRESS default keeps a pre-command value from being reset.

    Each non-repeatable flag shares the top-level dest with its subcommand
    clone, so a ``status`` parse returning the default would silently erase
    what the operator wrote before the command.
    """
    parser = create_parser()
    cases = [
        (["--lang", "python", "status"], "lang", "python"),
        (["--log-level", "debug", "status"], "log_level", "debug"),
        (["--trust-plugins", "status"], "trust_plugins", True),
        (["--untrusted-project", "status"], "untrusted_project", True),
    ]
    for argv, attribute, expected in cases:
        args = parser.parse_args(argv)
        assert args.command == "status", argv
        assert getattr(args, attribute) == expected, argv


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


_BOUNDED_NUMERIC_FLAGS = [
    pytest.param(("tree",), ["tree"], "--depth", 1, id="tree-depth"),
    pytest.param(("tree",), ["tree"], "--min-loc", 0, id="tree-min-loc"),
    pytest.param(("show",), ["show", "unused"], "--top", 1, id="show-top"),
    pytest.param(("backlog",), ["backlog"], "--count", 1, id="backlog-count"),
    pytest.param(("next",), ["next"], "--count", 1, id="next-count"),
    pytest.param(("detect",), ["detect", "unused"], "--top", 1, id="detect-top"),
    pytest.param(("plan", "queue"), ["plan", "queue"], "--top", 0, id="plan-queue-top"),
    pytest.param(
        ("plan", "commit-log", "history"),
        ["plan", "commit-log", "history"],
        "--top",
        0,
        id="commit-log-history-top",
    ),
]


@pytest.mark.parametrize("path,argv,flag,floor", _BOUNDED_NUMERIC_FLAGS)
def test_bounded_numeric_flag_uses_the_shared_validator(
    path: tuple[str, ...], argv: list[str], flag: str, floor: int
) -> None:
    """One validator per bound, imported from the leaf -- not a per-file copy.

    Previously these were plain ``type=int``, so the refusal never happened:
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
    del floor
    with pytest.raises(SystemExit) as excinfo:
        create_parser().parse_args([*argv, flag, "banana"])
    assert excinfo.value.code == EXIT_USAGE
    err = capsys.readouterr().err
    assert "expected an integer, got 'banana'" in err
    assert "invalid positive_int" not in err
    assert "invalid non_negative_int" not in err


_ATTESTED_COMMANDS = [
    pytest.param(("suppress",), ["suppress", "some/pattern.py"], id="suppress"),
    pytest.param(("exclude",), ["exclude", "some/pattern.py"], id="exclude"),
    pytest.param(("zone", "set"), ["zone", "set", "a.py", "test"], id="zone-set"),
    pytest.param(
        ("config", "set"), ["config", "set", "exclude", "some/pattern.py"], id="config-set"
    ),
]

def _attest_help(parser_path: tuple[str, ...]) -> str:
    """The collapsed ``--attest`` help an operator actually reads."""
    help_text = (
        _option_action(_subparser(create_parser(), *parser_path), "--attest").help or ""
    )
    return " ".join(help_text.split())


@pytest.mark.parametrize("path,argv", _ATTESTED_COMMANDS)
def test_attest_help_states_the_substantive_requirement(
    path: tuple[str, ...], argv: list[str]
) -> None:
    """The gate requires a substantive statement now: help must say so, and
    must not resurrect the mandatory magic phrases ('not gaming', 'i have
    actually') that operators could satisfy by echoing the error message."""
    help_text = _attest_help(path)
    assert "substantive" in help_text
    assert "not a placeholder" in help_text
    assert "not gaming" not in help_text.lower()
    assert "i have actually" not in help_text.lower()


@pytest.mark.parametrize("path,argv", _ATTESTED_COMMANDS)
def test_attest_example_is_accepted_by_the_gate_it_triggers(
    path: tuple[str, ...], argv: list[str]
) -> None:
    """A plain operator statement satisfies the gate (no example wording
    is required -- the help no longer prints a copy-paste phrase)."""
    _attest_help(path)  # help renders
    assert validate_attestation("Removed the unused import in foo.py.")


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
    assert ", ".join(gated) in help_text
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
    assert ", ".join(sorted(ATTESTED_OPERATOR_LEVER_KEYS)) in help_text
    for refused in ("trust_plugins", "trusted_plugins"):
        assert refused not in help_text, (
            f"the help offers --attest for {refused}, which config set refuses"
        )


def test_propagated_option_clone_preserves_action_shape() -> None:
    """The subcommand copy must keep nargs/const/required and coercion."""
    from amussis.app.cli_support.parser import _clone_global_option

    parent = argparse.ArgumentParser()
    parent.add_argument(
        "--pick",
        nargs="?",
        const="auto",
        required=True,
        type=str.upper,
        choices=("AUTO", "V"),
        metavar="VALUE",
    )
    child = argparse.ArgumentParser()
    _clone_global_option(child, _option_action(parent, "--pick"))

    clone = _option_action(child, "--pick")
    assert clone.nargs == "?"
    assert clone.const == "auto"
    assert clone.required is True
    assert clone.type is str.upper
    assert clone.choices == ("AUTO", "V")
    assert clone.metavar == "VALUE"
    assert child.parse_args(["--pick"]).pick == "AUTO"
    assert child.parse_args(["--pick", "v"]).pick == "V"
    with pytest.raises(SystemExit):
        child.parse_args([])


def test_propagated_append_option_clone_preserves_shape() -> None:
    """A repeatable global clone stays append, keeps choices, defaults SUPPRESS."""
    from amussis.app.cli_support.parser import _clone_global_option

    parent = argparse.ArgumentParser()
    parent.add_argument(
        "--pick",
        action="append",
        choices=("A", "B"),
        default=None,
        help="repeatable choice",
    )
    child = argparse.ArgumentParser()
    _clone_global_option(child, _option_action(parent, "--pick"))

    clone = _option_action(child, "--pick")
    assert type(clone) is argparse._AppendAction
    assert clone.choices == ("A", "B")
    assert clone.default == argparse.SUPPRESS
    assert not hasattr(child.parse_args([]), "pick")
    assert child.parse_args(["--pick", "A", "--pick", "B"]).pick == ["A", "B"]
    with pytest.raises(SystemExit):
        child.parse_args(["--pick", "C"])


def test_propagated_option_clone_refuses_extend_action() -> None:
    """``extend`` subclasses ``_AppendAction``; cloning it as append nests lists."""
    from amussis.app.cli_support.parser import _clone_global_option

    parent = argparse.ArgumentParser()
    parent.add_argument("--pick", action="extend", nargs="+", default=None)
    child = argparse.ArgumentParser()

    with pytest.raises(
        TypeError, match="unsupported global option action _ExtendAction"
    ):
        _clone_global_option(child, _option_action(parent, "--pick"))
    assert not any("--pick" in action.option_strings for action in child._actions)


def test_propagated_option_clone_refuses_unsupported_action() -> None:
    """An unknown action type must fail loudly instead of degrading to store."""
    from amussis.app.cli_support.parser import _clone_global_option

    parent = argparse.ArgumentParser()
    parent.add_argument("--verbose", action="count", default=0)

    with pytest.raises(TypeError, match="unsupported global option action"):
        _clone_global_option(
            argparse.ArgumentParser(), _option_action(parent, "--verbose")
        )


def test_global_exclude_merges_with_subcommand_values_in_argv_order() -> None:
    """`--exclude` before and after the subcommand both contribute."""
    parser = create_parser()

    before = parser.parse_args(["--exclude", "a", "scan"])
    assert before.exclude == ["a"]

    after = parser.parse_args(["scan", "--exclude", "b", "--exclude", "c"])
    assert after.exclude == ["b", "c"]

    both = parser.parse_args(["--exclude", "a", "scan", "--exclude", "b"])
    assert both.exclude == ["a", "b"]
    assert not hasattr(both, "exclude_sub")

    nested = parser.parse_args(
        ["--exclude", "a", "plan", "queue", "--exclude", "b"]
    )
    assert nested.exclude == ["a", "b"]
    assert not hasattr(nested, "exclude_sub")


@pytest.mark.parametrize("command", ["suppress", "exclude"])
def test_operator_lever_commands_do_not_inherit_global_exclude(
    command: str, capsys
) -> None:
    """Each operator-lever command keeps one positional pattern lever.

    Inheriting the global ``--exclude`` would accept
    ``amussis exclude pattern --exclude extra`` and fold both spellings into
    the same operator-wide exclusion list.
    """
    parser = create_parser()
    lever_parser = _subparser(parser, command)
    assert not any(
        "--exclude" in action.option_strings for action in lever_parser._actions
    )

    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args([command, "pattern", "--exclude", "extra"])
    assert excinfo.value.code == EXIT_USAGE
    assert "unrecognized arguments: --exclude extra" in capsys.readouterr().err

    before = parser.parse_args(["--exclude", "extra", command, "pattern"])
    assert before.exclude == ["extra"]
    assert not hasattr(before, "exclude_sub")


def test_allow_tool_execution_accepts_repeatable_pre_command_values() -> None:
    """Repeated capabilities before the command all survive and merge."""
    assert {"cli", "network"} <= KNOWN_TOOL_CAPABILITIES
    args = create_parser().parse_args(
        [
            "--allow-tool-execution",
            "cli",
            "--allow-tool-execution",
            "network",
            "status",
        ]
    )
    assert args.allow_tool_execution == ["cli", "network"]
    assert not hasattr(args, "allow_tool_execution_sub")


def test_allow_tool_execution_merges_before_and_after_the_command() -> None:
    """A capability on each side of ``status`` merges in argv order."""
    args = create_parser().parse_args(
        [
            "--allow-tool-execution",
            "cli",
            "status",
            "--allow-tool-execution",
            "network",
        ]
    )
    assert args.allow_tool_execution == ["cli", "network"]
    assert not hasattr(args, "allow_tool_execution_sub")


def test_nested_global_repeatable_options_keep_intermediate_values() -> None:
    """Values given at intermediate subcommands survive a leaf copy."""
    parser = create_parser()

    mid = parser.parse_args(["plan", "--exclude", "a", "queue", "--exclude", "b"])
    assert mid.exclude == ["a", "b"]
    assert not hasattr(mid, "exclude_sub")
    assert not hasattr(mid, "exclude_sub_2")

    deep = parser.parse_args(
        [
            "--exclude",
            "root",
            "plan",
            "--exclude",
            "a",
            "cluster",
            "--exclude",
            "m",
            "create",
            "alpha",
            "--exclude",
            "b",
        ]
    )
    assert deep.exclude == ["root", "a", "m", "b"]
    assert not hasattr(deep, "exclude_sub")
    assert not hasattr(deep, "exclude_sub_2")
    assert not hasattr(deep, "exclude_sub_3")

    consent = parser.parse_args(
        [
            "plan",
            "--allow-tool-execution",
            "cli",
            "queue",
            "--allow-tool-execution",
            "network",
        ]
    )
    assert consent.allow_tool_execution == ["cli", "network"]
    assert not hasattr(consent, "allow_tool_execution_sub")
    assert not hasattr(consent, "allow_tool_execution_sub_2")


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
