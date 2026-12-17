"""Regression grid for shell-safe emitted ``plan resolve`` commands."""

from __future__ import annotations

import os
import shlex
import subprocess

import pytest

import amussis.app.commands.next.render_nudges as nudges_mod
from amussis.base.exec_resolution import split_windows_command
from amussis.cli import create_parser
from amussis.engine._work_queue.core import ATTEST_EXAMPLE
from amussis.engine._work_queue.helpers import primary_command_for_issue

MARKER_NAME = "pwned"

HOSTILE_IDS = [
    pytest.param('smells::a"b.py::f', id="double-quote"),
    pytest.param("smells::a$HOME.py::f", id="dollar"),
    pytest.param("smells::a`echo pwned`.py::f", id="backtick"),
    pytest.param("smells::dir\\file.py::f", id="backslash"),
    pytest.param("smells::trailing\\", id="trailing-backslash"),
    pytest.param("smells::a b.py::f", id="space"),
    pytest.param("smells::a; touch pwned; b.py::f", id="semicolon"),
    pytest.param("smells::$(touch pwned).py::f", id="command-substitution"),
]


def _work_queue_resolve_command(item_id: str) -> str:
    return primary_command_for_issue(
        {"id": item_id, "detector": "smells", "detail": {}}
    )


def _hint_commands(monkeypatch, capsys, item_id: str) -> tuple[str, str]:
    monkeypatch.setattr(nudges_mod, "colorize", lambda text, _style: text)
    nudges_mod.render_single_item_resolution_hint(
        [{"id": item_id, "kind": "issue", "detail": {}}]
    )
    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    resolve = next(
        line for line in lines if line.startswith("amussis plan resolve ")
    )
    skip = next(line for line in lines if line.startswith("amussis plan skip "))
    return resolve, skip


@pytest.fixture(scope="module")
def cli_parser():
    return create_parser()


@pytest.mark.parametrize("item_id", HOSTILE_IDS)
def test_hidden_ids_round_trip_through_shell_parsers(
    item_id, monkeypatch, capsys
) -> None:
    hint_resolve, hint_skip = _hint_commands(monkeypatch, capsys, item_id)
    commands = {
        "work_queue": (
            _work_queue_resolve_command(item_id),
            [
                "amussis",
                "plan",
                "resolve",
                item_id,
                "--note",
                "<what you did>",
                "--confirm",
            ],
        ),
        "resolution_hint_resolve": (
            hint_resolve,
            [
                "amussis",
                "plan",
                "resolve",
                item_id,
                "--note",
                "<what you did>",
                "--confirm",
            ],
        ),
        "resolution_hint_skip": (
            hint_skip,
            [
                "amussis",
                "plan",
                "skip",
                "--permanent",
                item_id,
                "--note",
                "<why>",
                "--attest",
                ATTEST_EXAMPLE,
            ],
        ),
    }

    for source, (command, expected) in commands.items():
        assert shlex.split(command) == expected, source
        assert split_windows_command(command) == expected, source


@pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh quoting contract")
@pytest.mark.parametrize("item_id", HOSTILE_IDS)
def test_posix_shell_executes_emitted_commands_without_substitution(
    item_id, monkeypatch, capsys, tmp_path
) -> None:
    hint_resolve, hint_skip = _hint_commands(monkeypatch, capsys, item_id)
    commands = {
        "work_queue": _work_queue_resolve_command(item_id),
        "resolution_hint_resolve": hint_resolve,
        "resolution_hint_skip": hint_skip,
    }

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_amussis = bin_dir / "amussis"
    argv_file = tmp_path / "argv.txt"
    fake_amussis.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$@\" > \"$AMUSSIS_ARGV_FILE\"\n",
        encoding="utf-8",
    )
    fake_amussis.chmod(0o755)

    env = os.environ.copy()
    env["PATH"] = os.pathsep.join(
        [str(bin_dir), env.get("PATH", ""), "/usr/bin", "/bin"]
    )
    env["AMUSSIS_ARGV_FILE"] = str(argv_file)

    for source, command in commands.items():
        argv_file.unlink(missing_ok=True)
        result = subprocess.run(
            ["/bin/sh", "-c", command],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, f"{source}: {result.stderr}"
        assert not (tmp_path / MARKER_NAME).exists(), source
        executed = argv_file.read_text(encoding="utf-8").splitlines()
        assert executed == shlex.split(command)[1:], source


@pytest.mark.parametrize("item_id", HOSTILE_IDS)
def test_emitted_resolve_command_parser_round_trip_no_usage_exit(
    item_id, monkeypatch, capsys, cli_parser
) -> None:
    hint_resolve, _hint_skip = _hint_commands(monkeypatch, capsys, item_id)
    commands = (
        _work_queue_resolve_command(item_id),
        hint_resolve,
    )

    for command in commands:
        argv = shlex.split(command)
        try:
            args = cli_parser.parse_args(argv[1:])
        except SystemExit as exc:
            pytest.fail(
                f"emitted resolve command exited {exc.code} "
                f"(usage exit 2 is forbidden): {command!r}"
            )
        assert args.command == "plan"
        assert args.plan_action == "resolve"
        assert args.patterns == [item_id]
        assert args.note == "<what you did>"
        assert args.confirm is True
