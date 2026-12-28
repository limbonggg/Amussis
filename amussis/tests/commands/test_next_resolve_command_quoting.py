"""Regression grid for shell-safe emitted issue and cluster commands."""

from __future__ import annotations

import os
import shlex
import subprocess

import pytest

import amussis.app.commands.helpers.queue_progress_render as queue_progress_render_mod
import amussis.app.commands.next.render as next_render_mod
import amussis.app.commands.next.render_nudges as nudges_mod
import amussis.app.commands.next.render_support as render_support_mod
import amussis.app.commands.plan.cluster.ops_display as cluster_ops_display_mod
import amussis.app.commands.plan.queue_render as queue_render_mod
import amussis.app.commands.plan.triage.confirmations.organize as organize_confirmation_mod
from amussis.app.commands.detect import _unknown_detector_message
from amussis.app.commands.helpers.queue_progress import QueueBreakdown
from amussis.app.commands.helpers.subjective import subjective_rerun_command
from amussis.app.commands.review.importing.output import (
    _print_import_error_hints,
    _print_issues_only_policy_notice,
)
from amussis.base.exec_resolution import split_windows_command
from amussis.cli import create_parser
from amussis.engine._plan.schema import empty_plan
from amussis.engine._work_queue.core import ATTEST_EXAMPLE
from amussis.engine._work_queue.helpers import primary_command_for_issue
from amussis.engine._work_queue.plan_order import collapse_clusters
from amussis.engine.plan_ops import create_cluster
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
)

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

HOSTILE_CLUSTER_NAMES = [
    pytest.param("xc$(touch pwned) y", id="command-substitution"),
    pytest.param('xc"quoted" y', id="double-quote"),
    pytest.param("xc`touch pwned` y", id="backtick"),
    pytest.param("xc\\path y", id="backslash"),
    pytest.param("xc\\", id="trailing-backslash"),
    pytest.param("xc; touch pwned; y", id="semicolon"),
]

HOSTILE_DIMENSION_KEYS = [
    pytest.param("dim$(touch pwned)", id="command-substitution"),
    pytest.param("dim`touch pwned`", id="backtick"),
    pytest.param("dim; touch pwned;", id="semicolon"),
    pytest.param("dim with space", id="space"),
    pytest.param("dim'quote", id="single-quote"),
]

HOSTILE_PATHS = [
    pytest.param("packet$(touch pwned).json", id="command-substitution"),
    pytest.param("packet`touch pwned`.json", id="backtick"),
    pytest.param("packet; touch pwned;.json", id="semicolon"),
    pytest.param("packet with space.json", id="space"),
    pytest.param("packet'quote.json", id="single-quote"),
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


def _command_from_line(line: str) -> str:
    idx = line.find("amussis ")
    assert idx >= 0, line
    return line[idx:]


def _cluster_action_commands(
    cluster_name: str, actions: dict[str, str]
) -> dict[str, tuple[str, list[str]]]:
    return {
        "cluster_action.resolve_all": (
            actions["resolve_all"],
            [
                "amussis",
                "plan",
                "resolve",
                cluster_name,
                "--note",
                "<what you did>",
                "--confirm",
            ],
        ),
        "cluster_action.drill_in": (
            actions["drill_in"],
            ["amussis", "next", "--cluster", cluster_name, "--count", "10"],
        ),
        "cluster_action.focus": (
            actions["focus"],
            ["amussis", "plan", "focus", cluster_name],
        ),
        "cluster_action.skip": (
            actions["skip"],
            ["amussis", "plan", "skip", cluster_name],
        ),
    }


def _find_emitted_command(lines: list[str], prefix: str) -> str:
    return next(c for c in lines if c.startswith(prefix))


def _add_cluster_show_commands(
    monkeypatch,
    capsys,
    cluster_name: str,
    commands: dict[str, tuple[str, list[str]]],
) -> None:
    monkeypatch.setattr(cluster_ops_display_mod, "colorize", lambda text, _style: text)
    cluster_ops_display_mod._print_cluster_commands(cluster_name)
    out = capsys.readouterr().out
    ops_commands = [
        _command_from_line(line)
        for line in out.splitlines()
        if "amussis " in line
    ]
    commands["cluster_show.resolve_all"] = (
        _find_emitted_command(ops_commands, "amussis plan resolve "),
        [
            "amussis",
            "plan",
            "resolve",
            cluster_name,
            "--note",
            "<what you did>",
            "--attest",
            "...",
        ],
    )
    commands["cluster_show.drill_in"] = (
        _find_emitted_command(ops_commands, "amussis next "),
        ["amussis", "next", "--cluster", cluster_name, "--count", "10"],
    )
    commands["cluster_show.skip"] = (
        _find_emitted_command(ops_commands, "amussis plan skip "),
        ["amussis", "plan", "skip", cluster_name],
    )


def _add_queue_banner_command(
    monkeypatch,
    capsys,
    cluster_name: str,
    commands: dict[str, tuple[str, list[str]]],
) -> None:
    monkeypatch.setattr(queue_render_mod, "colorize", lambda text, _style: text)
    queue_item = {
        "id": f"cluster::{cluster_name}",
        "cluster_name": cluster_name,
        "summary": "Cluster summary",
        "primary_command": "",
        "member_count": 1,
        "action_type": "manual_fix",
        "members": [],
    }
    queue_render_mod._render_cluster_banner(queue_item, 1, set())
    out = capsys.readouterr().out
    drill_line = next(line for line in out.splitlines() if "Drill in:" in line)
    commands["queue_banner.drill_in"] = (
        _command_from_line(drill_line),
        ["amussis", "plan", "queue", "--cluster", cluster_name],
    )


def _add_queue_progress_commands(
    cluster_name: str,
    commands: dict[str, tuple[str, list[str]]],
) -> None:
    for source, ephemeral in (
        ("queue_progress.persisted_focus", False),
        ("queue_progress.ephemeral_focus", True),
    ):
        block = queue_progress_render_mod.format_queue_block(
            QueueBreakdown(
                queue_total=1,
                plan_ordered=1,
                focus_cluster=cluster_name,
                focus_cluster_count=1,
                focus_cluster_total=1,
                focus_ephemeral=ephemeral,
            )
        )
        focus_line = next(
            text for text, _style in block if "amussis next --cluster " in text
        )
        command = focus_line[focus_line.index("amussis next --cluster "):].rstrip("`")
        commands[source] = (
            command,
            ["amussis", "next", "--cluster", cluster_name, "--count", "10"],
        )


def _add_plan_order_commands(
    cluster_name: str,
    commands: dict[str, tuple[str, list[str]]],
) -> None:
    action = "amussis autofix unused-imports --dry-run"
    members = [
        {
            "id": f"unused::src/f{index}.py::u",
            "detector": "unused",
            "file": f"src/f{index}.py",
            "summary": "Unused import",
            "primary_command": action,
            "detail": {},
        }
        for index in range(2)
    ]
    member_ids = [member["id"] for member in members]
    autofix_plan = {
        "clusters": {
            cluster_name: {
                "auto": True,
                "action": action,
                "action_type": "auto_fix",
                "issue_ids": member_ids,
            }
        },
        "queue_order": member_ids,
    }
    autofix_items = collapse_clusters(
        [dict(member) for member in members], autofix_plan
    )
    assert len(autofix_items) == 1
    assert autofix_items[0]["autofix_hint"] == action
    commands["plan_order.autofix_hint"] = (
        str(autofix_items[0]["primary_command"]),
        ["amussis", "next", "--cluster", cluster_name, "--count", "10"],
    )

    fallback_plan = {
        "clusters": {
            cluster_name: {
                "auto": False,
                "action": "",
                "issue_ids": member_ids,
            }
        },
        "queue_order": member_ids,
    }
    fallback_items = collapse_clusters(
        [dict(member) for member in members], fallback_plan
    )
    assert len(fallback_items) == 1
    assert fallback_items[0]["autofix_hint"] is None
    commands["plan_order.fallback"] = (
        str(fallback_items[0]["primary_command"]),
        ["amussis", "next", "--cluster", cluster_name, "--count", "10"],
    )


def _add_organize_commands(
    monkeypatch,
    capsys,
    cluster_name: str,
    commands: dict[str, tuple[str, list[str]]],
) -> None:
    monkeypatch.setattr(
        organize_confirmation_mod, "colorize", lambda text, _style: text
    )
    organize_plan = {
        "clusters": {
            cluster_name: {"depends_on_clusters": []},
            "beta": {"depends_on_clusters": []},
        }
    }
    organize_confirmation_mod._print_cluster_overlap_notes(
        organize_plan, [(cluster_name, "beta", ["src/shared.py"])]
    )
    out = capsys.readouterr().out
    organize_commands = [
        _command_from_line(line)
        for line in out.splitlines()
        if "amussis plan cluster update " in line
    ]
    assert len(organize_commands) == 2
    commands["organize.depends_on"] = (
        organize_commands[0],
        [
            "amussis",
            "plan",
            "cluster",
            "update",
            "beta",
            "--depends-on",
            cluster_name,
        ],
    )
    commands["organize.inverse"] = (
        organize_commands[1],
        [
            "amussis",
            "plan",
            "cluster",
            "update",
            cluster_name,
            "--depends-on",
            "beta",
        ],
    )


def _add_next_drill_commands(
    monkeypatch,
    capsys,
    plan: dict,
    cluster_name: str,
    commands: dict[str, tuple[str, list[str]]],
) -> None:
    monkeypatch.setattr(next_render_mod, "colorize", lambda text, _style: text)
    monkeypatch.setattr(
        next_render_mod, "read_contained_code_snippet", lambda *a, **k: None
    )
    monkeypatch.setattr(render_support_mod, "colorize", lambda text, _style: text)
    issue_item = {
        "id": "smells::src/a.py::x",
        "detector": "smells",
        "file": "src/a.py",
        "summary": "Issue summary",
        "confidence": "high",
        "detail": {},
        "primary_command": "",
    }
    next_render_mod.render_terminal_items(
        [issue_item],
        {},
        {},
        group="item",
        explain=False,
        plan=plan,
        cluster_filter=cluster_name,
    )
    out = capsys.readouterr().out
    step_line = next(line for line in out.splitlines() if "Step detail:" in line)
    done_line = next(line for line in out.splitlines() if "Mark step done:" in line)
    commands["next_drill.step_detail"] = (
        _command_from_line(step_line),
        ["amussis", "plan", "cluster", "show", cluster_name],
    )
    commands["next_drill.mark_step_done"] = (
        _command_from_line(done_line),
        [
            "amussis",
            "plan",
            "cluster",
            "update",
            cluster_name,
            "--done-step",
            "N",
        ],
    )


def _cluster_emitted_commands(
    monkeypatch, capsys, cluster_name: str
) -> dict[str, tuple[str, list[str]]]:
    plan = empty_plan()
    cluster = create_cluster(plan, cluster_name, description="Cleanup")
    assert cluster["name"] == cluster_name
    plan["clusters"][cluster_name]["issue_ids"] = ["smells::src/a.py::x"]
    plan["clusters"][cluster_name]["action_steps"] = [{"title": "Do work"}]

    actions = render_support_mod.cluster_action_commands(cluster_name)
    commands = _cluster_action_commands(cluster_name, actions)
    _add_cluster_show_commands(monkeypatch, capsys, cluster_name, commands)
    _add_queue_banner_command(monkeypatch, capsys, cluster_name, commands)
    _add_queue_progress_commands(cluster_name, commands)
    _add_plan_order_commands(cluster_name, commands)
    _add_organize_commands(monkeypatch, capsys, cluster_name, commands)
    _add_next_drill_commands(monkeypatch, capsys, plan, cluster_name, commands)
    return commands


def _install_fake_amussis(tmp_path):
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
    return env, argv_file


def _assert_posix_shell_commands_safe(commands: dict[str, str], tmp_path) -> None:
    env, argv_file = _install_fake_amussis(tmp_path)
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


def _unwrap_backticks(command: str) -> str:
    assert command.startswith("`") and command.endswith("`"), command
    return command[1:-1]


def _dimension_commands(monkeypatch, capsys, dim_key: str) -> dict[str, str]:
    commands = {
        "subjective_rerun": _unwrap_backticks(
            subjective_rerun_command([{"cli_keys": [dim_key]}])
        ),
        "work_queue": primary_command_for_issue(
            {
                "id": "subjective_review::x",
                "detector": "subjective_review",
                "work_item_kind": "assessment_request",
                "detail": {"dimension": dim_key},
            }
        ),
    }

    monkeypatch.setattr(nudges_mod, "colorize", lambda text, _style: text)
    nudges_mod.render_single_item_resolution_hint(
        [
            {
                "id": "subjective_review::x",
                "kind": "issue",
                "work_item_kind": "assessment_request",
                "detail": {"dimension": dim_key},
            }
        ]
    )
    out = capsys.readouterr().out
    commands["resolution_hint"] = next(
        line.strip()
        for line in out.splitlines()
        if line.strip().startswith("amussis review --prepare")
    )
    return commands


def _emitted_command(line: str) -> str:
    idx = line.find("amussis ")
    assert idx >= 0, line
    end = line.rfind("`")
    return line[idx:end].strip() if end >= idx else line[idx:].strip()


def _commands_from_text(text: str, *, prefix: str) -> list[str]:
    return [
        _emitted_command(line)
        for line in text.splitlines()
        if prefix in line and "amussis " in line
    ]


def _import_hint_commands(capsys, import_file: str) -> dict[str, str]:
    colorize_fn = lambda text, _style: text
    commands: dict[str, str] = {}
    for source, error in (
        ("attested_external", "--attested-external requires a non-empty --attest"),
        ("manual_override", "--manual-override requires --attest"),
        (
            "provenance",
            "--attested-external requires valid blind packet provenance",
        ),
    ):
        _print_import_error_hints(
            [error], import_file=import_file, colorize_fn=colorize_fn
        )
        captured = capsys.readouterr()
        for index, command in enumerate(
            _commands_from_text(captured.err, prefix="amussis")
        ):
            commands[f"{source}.{index}"] = command

    _print_issues_only_policy_notice(
        AssessmentImportPolicyModel(
            assessments_present=True, assessment_count=1, reason="untrusted source"
        ),
        import_file=import_file,
        colorize_fn=colorize_fn,
    )
    captured = capsys.readouterr()
    for index, command in enumerate(
        _commands_from_text(captured.out, prefix="amussis")
    ):
        commands[f"issues_only.{index}"] = command
    return commands


def _scan_hint_commands(scan_path: str) -> dict[str, str]:
    message = _unknown_detector_message(
        detector_input="Dupes",
        lang_name="python",
        detect_commands={},
        scan_path=scan_path,
    )
    commands: dict[str, str] = {}
    for line in message.splitlines():
        stripped = line.strip()
        if stripped.startswith("Run: amussis "):
            commands["scan"] = stripped[len("Run: "):]
        elif stripped.startswith("Then inspect: amussis "):
            commands["show"] = stripped[len("Then inspect: "):]
    return commands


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
    _assert_posix_shell_commands_safe(commands, tmp_path)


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


@pytest.mark.parametrize("cluster_name", HOSTILE_CLUSTER_NAMES)
def test_hostile_cluster_names_round_trip_through_shell_parsers(
    cluster_name, monkeypatch, capsys
) -> None:
    commands = _cluster_emitted_commands(monkeypatch, capsys, cluster_name)
    for source, (command, expected) in commands.items():
        assert shlex.split(command) == expected, source
        assert split_windows_command(command) == expected, source


@pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh quoting contract")
@pytest.mark.parametrize("cluster_name", HOSTILE_CLUSTER_NAMES)
def test_posix_shell_executes_cluster_commands_without_substitution(
    cluster_name, monkeypatch, capsys, tmp_path
) -> None:
    commands = _cluster_emitted_commands(monkeypatch, capsys, cluster_name)
    _assert_posix_shell_commands_safe(
        {source: command for source, (command, _expected) in commands.items()},
        tmp_path,
    )


@pytest.mark.parametrize("dim_key", HOSTILE_DIMENSION_KEYS)
def test_hostile_dimension_keys_round_trip_through_shell_parsers(
    dim_key, monkeypatch, capsys
) -> None:
    commands = _dimension_commands(monkeypatch, capsys, dim_key)
    for source, command in commands.items():
        argv = shlex.split(command)
        assert argv[:2] == ["amussis", "review"], source
        assert argv[argv.index("--dimensions") + 1] == dim_key, source
        assert split_windows_command(command) == argv, source


@pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh quoting contract")
@pytest.mark.parametrize("dim_key", HOSTILE_DIMENSION_KEYS)
def test_posix_shell_executes_dimension_commands_without_substitution(
    dim_key, monkeypatch, capsys, tmp_path
) -> None:
    _assert_posix_shell_commands_safe(
        _dimension_commands(monkeypatch, capsys, dim_key), tmp_path
    )


@pytest.mark.parametrize("import_file", HOSTILE_PATHS)
def test_hostile_import_paths_round_trip_through_shell_parsers(
    import_file, capsys
) -> None:
    commands = _import_hint_commands(capsys, import_file)
    assert commands
    for source, command in commands.items():
        argv = shlex.split(command)
        flag = next(
            flag for flag in ("--import", "--validate-import") if flag in argv
        )
        assert argv[argv.index(flag) + 1] == import_file, source
        assert split_windows_command(command) == argv, source


@pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh quoting contract")
@pytest.mark.parametrize("import_file", HOSTILE_PATHS)
def test_posix_shell_executes_import_commands_without_substitution(
    import_file, capsys, tmp_path
) -> None:
    _assert_posix_shell_commands_safe(
        _import_hint_commands(capsys, import_file), tmp_path
    )


@pytest.mark.parametrize("scan_path", HOSTILE_PATHS)
def test_hostile_scan_paths_round_trip_through_shell_parsers(scan_path) -> None:
    commands = _scan_hint_commands(scan_path)
    assert set(commands) == {"scan", "show"}
    scan_argv = shlex.split(commands["scan"])
    assert scan_argv == ["amussis", "scan", "--path", scan_path]
    assert split_windows_command(commands["scan"]) == scan_argv
    assert shlex.split(commands["show"]) == ["amussis", "show", "dupes"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX /bin/sh quoting contract")
@pytest.mark.parametrize("scan_path", HOSTILE_PATHS)
def test_posix_shell_executes_scan_commands_without_substitution(
    scan_path, tmp_path
) -> None:
    commands = _scan_hint_commands(scan_path)
    _assert_posix_shell_commands_safe(
        {"scan": commands["scan"], "show": commands["show"]}, tmp_path
    )
