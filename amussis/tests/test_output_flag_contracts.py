"""Every command accepting ``--output`` refuses an empty value.

``--output ""`` used to be absorbed as "no output" by most commands: an unset
shell variable (``--output "$OUT"``) printed the payload and silently skipped
the file the caller asked for.  ``plan`` already refused it in its own
command; the guard must reach every command that declares the flag.
"""

from __future__ import annotations

import argparse
import sys

import pytest

from amussis import cli
from amussis.base.exception_sets import EXIT_USAGE

# Parser path -> the argv that exercises the command's own ``--output`` flag.
# ``plan`` copies the flag onto its document subcommands (trailing spelling);
# both spellings must reach the same guard.
OUTPUT_INVOCATIONS: dict[tuple[str, ...], list[str]] = {
    ("next",): ["next", "--output", ""],
    ("backlog",): ["backlog", "--output", ""],
    ("show",): ["show", "*", "--output", ""],
    ("viz",): ["viz", "--output", ""],
    ("export",): ["export", "--output", ""],
    ("plan",): ["plan", "--output", ""],
    ("plan", "show"): ["plan", "show", "--output", ""],
    ("plan", "queue"): ["plan", "queue", "--output", ""],
    ("plan", "schema"): ["plan", "schema", "--output", ""],
    ("plan", "cluster", "export"): [
        "plan",
        "cluster",
        "export",
        "alpha",
        "--output",
        "",
    ],
}


def _subparsers(parser: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    return None


def _parsers_with_output(
    parser: argparse.ArgumentParser, path: tuple[str, ...] = ()
) -> set[tuple[str, ...]]:
    found: set[tuple[str, ...]] = set()
    subparsers = _subparsers(parser)
    if subparsers is None:
        return found
    for name, child in subparsers.choices.items():
        child_path = (*path, name)
        if any("--output" in action.option_strings for action in child._actions):
            found.add(child_path)
        found |= _parsers_with_output(child, child_path)
    return found


def _run_cli(monkeypatch, root, capsys, argv: list[str]) -> tuple[int, str, str]:
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["amussis", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    else:
        code = 0
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_inventory_covers_every_output_flag():
    """A new ``--output`` flag cannot be added without a contract test."""
    assert _parsers_with_output(cli.create_parser()) == set(OUTPUT_INVOCATIONS)


@pytest.mark.parametrize(
    ("parser_path", "argv"),
    list(OUTPUT_INVOCATIONS.items()),
    ids=lambda value: "-".join(value) if isinstance(value, tuple) else "",
)
def test_empty_output_is_a_usage_error(
    tmp_path, monkeypatch, capsys, parser_path, argv
):
    code, out, err = _run_cli(monkeypatch, tmp_path, capsys, argv)

    assert code == EXIT_USAGE
    assert out == ""
    assert "--output" in err
    assert "must name a file" in err
    assert not (tmp_path / ".amussis" / "treemap.html").exists()


def test_plan_leading_output_spelling_refuses_empty_value(
    tmp_path, monkeypatch, capsys
):
    """``plan --output "" queue`` is the same bad input as the trailing form."""
    code, out, err = _run_cli(
        monkeypatch, tmp_path, capsys, ["plan", "--output", "", "queue"]
    )

    assert code == EXIT_USAGE
    assert out == ""
    assert "--output" in err
