"""Documented CLI examples: every amussis line parses and a curated subset runs.

The operating docs (README.md and docs/SKILL.md) are executable promises.  This
module extracts their bash/console examples, normalizes console prompts,
trailing comments and backslash continuations, and parses every literal
``amussis ...`` invocation with the real parser.  Placeholder examples
(``<pat>``, ``<path>``, ``[--dry-run]``) get concrete substitutions and stay
parser-only.

Fenced ``text`` blocks (such as README's "Hand it to your agent" prose) are
instructions, not shell examples, and stay out of scope; the README CI
workflow YAML is extracted separately for its scan/check recipe pair.

A curated ordered subset then runs through the real CLI subprocess harness
against a tiny Python project with an isolated operator config and
NO_COLOR=1, including the README CI recipe scan + check pair.  The check gate
must agree between its JSON document and process exit code, and scan state
must persist across commands.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import shlex
import subprocess
from pathlib import Path

from amussis.cli import create_parser
from amussis.tests._cli_harness import (
    loads_single_json,
    make_consumer_project,
    read_json,
    run_cli,
    state_file,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
README = REPO_ROOT / "README.md"
SKILL = REPO_ROOT / "docs" / "SKILL.md"
DOCS = (README, SKILL)

_FENCED_BASH_OR_CONSOLE = re.compile(
    r"(?ms)^```(?:bash|console)[^\n]*\n(.*?)^```"
)
_COMMAND_CANDIDATE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*"
    r"(?:(?:python3?)\s+-m\s+)?"
    r"amussis(?:\s|$)"
)
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PLACEHOLDER = re.compile(r"<([^<>]+)>")
_SHELL_BREAK = frozenset({";", "&&", "||", "|"})
_REDIRECTION = re.compile(r"^\d*[<>]")

#: Concrete substitutions for angle-bracket placeholders in documented lines.
#: They only need to satisfy the parser; the curated execution subset never
#: runs a placeholder line.
_PLACEHOLDER_VALUES: dict[str, str] = {
    "pat": "smells::*",
    "pattern": "smells::*",
    "path": "src/generated.py",
    "project-root": ".",
    "name": "alpha",
    "cluster": "alpha",
    "id": "smells::a",
    "a": "alpha",
    "b": "beta",
    "dimension": "naming",
    "reason": "reviewed",
    "file": "out.json",
}


def _placeholder_value(name: str) -> str:
    key = " ".join(name.lower().split())
    if key in _PLACEHOLDER_VALUES:
        return _PLACEHOLDER_VALUES[key]
    if key.startswith("statement naming"):
        return "naming"
    raise AssertionError(
        f"documented example gained an unhandled placeholder: <{name}>"
    )


def _substitute_placeholders(token: str) -> str:
    if token == "FILE":
        return "out.json"
    return _PLACEHOLDER.sub(
        lambda match: _placeholder_value(match.group(1)), token
    )


def _strip_prompt(line: str) -> str:
    stripped = line.lstrip()
    if stripped.startswith("$ "):
        return stripped[2:]
    return line


def _strip_comment(line: str) -> str:
    """Cut a trailing shell comment without touching ``#`` inside quotes."""
    quote: str | None = None
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if quote == "'":
            if char == "'":
                quote = None
            continue
        if char == "\\":
            escaped = True
            continue
        if quote is not None:
            if char == quote:
                quote = None
            continue
        if char in {"'", '"'}:
            quote = char
            continue
        if char == "#":
            return line[:index].rstrip()
    return line.rstrip()


def _logical_lines(block: str) -> list[str]:
    """Join backslash continuations and strip prompts and trailing comments."""
    lines: list[str] = []
    pending = ""
    for raw in block.splitlines():
        line = raw if pending else _strip_prompt(raw)
        line = _strip_comment(line).strip()
        if not line:
            continue
        if line.endswith("\\"):
            pending = f"{pending} {line[:-1]}".strip()
            continue
        if pending:
            line = f"{pending} {line}".strip()
            pending = ""
        lines.append(line)
    if pending:
        lines.append(pending)
    return lines


def _optional_clause_spans(line: str) -> list[tuple[int, int, str]]:
    """Find ``[--flag VALUE]`` clauses outside quotes."""
    spans: list[tuple[int, int, str]] = []
    quote: str | None = None
    escaped = False
    index = 0
    while index < len(line):
        char = line[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if quote == "'":
            if char == "'":
                quote = None
            index += 1
            continue
        if char == "\\":
            escaped = True
            index += 1
            continue
        if quote is not None:
            if char == quote:
                quote = None
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        if char == "[":
            end = line.find("]", index + 1)
            if end != -1:
                content = line[index + 1 : end]
                if content.strip().startswith("--"):
                    spans.append((index, end + 1, content))
                    index = end + 1
                    continue
        index += 1
    return spans


def _expand_optional_clauses(line: str) -> list[str]:
    """Return one variant per documented optional flag: absent and present."""
    variants = [line]
    for start, end, content in reversed(_optional_clause_spans(line)):
        expanded = []
        for variant in variants:
            expanded.append(variant[:start] + variant[end:])
            expanded.append(variant[:start] + content + variant[end:])
        variants = expanded
    return variants


def _strip_shell_tail(tokens: list[str]) -> list[str]:
    """Drop redirection and chained-command tokens after the amussis argv."""
    kept: list[str] = []
    for token in tokens:
        if token in _SHELL_BREAK or token.endswith(";"):
            break
        if not re.fullmatch(r"<[^<>]+>", token) and _REDIRECTION.match(token):
            break
        kept.append(token)
    return kept


def _documented_commands() -> list[tuple[str, tuple[str, ...]]]:
    """Every literal ``amussis ...`` argv in the docs' bash/console fences."""
    commands: list[tuple[str, tuple[str, ...]]] = []
    for path in DOCS:
        text = path.read_text(encoding="utf-8")
        for body in _FENCED_BASH_OR_CONSOLE.findall(text):
            for line in _logical_lines(body):
                if not _COMMAND_CANDIDATE.match(line):
                    continue
                for variant in _expand_optional_clauses(line):
                    tokens = shlex.split(variant)
                    index = 0
                    while (
                        index < len(tokens)
                        and _ENV_ASSIGNMENT.match(tokens[index])
                    ):
                        index += 1
                    if (
                        index + 1 < len(tokens)
                        and tokens[index] in {"python", "python3"}
                        and tokens[index + 1] == "-m"
                    ):
                        index += 2
                    assert index < len(tokens) and tokens[index] == "amussis", (
                        f"{path.name}: expected an amussis command in {line!r}"
                    )
                    raw_args = _strip_shell_tail(tokens[index + 1 :])
                    argv = tuple(
                        _substitute_placeholders(token) for token in raw_args
                    )
                    commands.append((f"{path.name}: {line}", argv))
    return commands


def _readme_ci_recipe_commands() -> list[tuple[str, ...]]:
    """The scan + check pair the README CI workflow YAML runs via amussis."""
    text = README.read_text(encoding="utf-8")
    section = text.split("## CI", 1)[1].split("\n## ", 1)[0]
    blocks = re.findall(r"(?ms)^```yaml[^\n]*\n(.*?)^```", section)
    assert blocks, "README CI section lost its workflow YAML"
    commands: list[tuple[str, ...]] = []
    for line in blocks[0].splitlines():
        match = re.match(r'\s*-\s*run:\s*"(.*)"\s*$', line)
        if match is None:
            continue
        tokens = shlex.split(match.group(1))
        for index, token in enumerate(tokens):
            if token == "amussis" or token.endswith("/amussis"):
                commands.append(tuple(tokens[index + 1 :]))
                break
    return commands


def _assert_parses(
    parser: argparse.ArgumentParser, source: str, argv: tuple[str, ...]
) -> None:
    stdout = io.StringIO()
    stderr = io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            parser.parse_args(list(argv))
    except SystemExit as exc:
        assert exc.code == 0, (
            f"{source} -> amussis {' '.join(argv)}\n"
            f"{stderr.getvalue()}{stdout.getvalue()}"
        )


def test_every_documented_amussis_command_parses() -> None:
    commands = _documented_commands()
    ci_commands = _readme_ci_recipe_commands()
    assert [argv[0] for argv in ci_commands] == ["scan", "check"]

    parser = create_parser()
    for source, argv in commands:
        _assert_parses(parser, source, argv)
    for argv in ci_commands:
        _assert_parses(parser, "README.md CI recipe", argv)

    documented = {argv for _, argv in commands}
    for required in (
        ("scan", "--path", "."),
        ("status",),
        ("next",),
        ("plan", "queue", "--top", "0"),
        ("plan", "triage", "--show-requirements"),
        ("config", "show"),
        ("show", "*", "--status", "open", "--no-budget"),
        ("backlog",),
        ("plan", "schema"),
        ("plan", "schema", "--output", "out.json"),
        ("plan", "apply", "payload.json"),
        ("plan", "apply", "payload.json", "--dry-run"),
        ("check", "--json"),
        ("check", "--policy", "mechanical-only"),
    ):
        assert required in documented, f"documented examples lost {required!r}"


def test_curated_documented_commands_execute_on_a_mini_project(
    tmp_path: Path,
) -> None:
    root = make_consumer_project(tmp_path)
    curated: list[tuple[str, ...]] = [
        ("scan", "--path", "."),
        ("status",),
        ("next",),
        ("plan", "queue", "--top", "0"),
        ("plan", "queue"),
        ("plan", "triage", "--show-requirements"),
        ("config", "show"),
        ("show", "*", "--status", "open", "--no-budget"),
        ("backlog",),
        ("plan", "schema"),
        ("check", "--json", "--policy", "mechanical-only"),
    ]
    ci_commands = _readme_ci_recipe_commands()
    assert [argv[0] for argv in ci_commands] == ["scan", "check"]

    def run(argv: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        result = run_cli(
            tmp_path,
            root,
            *argv,
            env_extra={"AMUSSIS_AGENT": "0"},
        )
        combined = result.stdout + result.stderr
        assert result.returncode != 2, (
            f"amussis {' '.join(argv)} exited 2:\n{combined}"
        )
        assert "unrecognized arguments" not in combined.lower(), (
            f"amussis {' '.join(argv)} reported an unrecognized argument:\n"
            f"{combined}"
        )
        return result

    first = run(curated[0])
    assert first.returncode == 0, first.stdout + first.stderr

    state_path = state_file(root)
    assert state_path.is_file(), "scan did not persist state under the root"
    first_state = read_json(state_path)
    first_history = list(first_state["scan_history"])
    assert first_history, "scan persisted no scan history"
    created = first_state["created"]

    for argv in curated[1:]:
        result = run(argv)
        if argv[0] == "check":
            assert result.returncode in {0, 3}, result.stdout + result.stderr
            payload = loads_single_json(result.stdout)
            assert payload["command"] == "check"
            assert payload["exit_code"] == result.returncode
            assert payload["ok"] is (result.returncode == 0)
            assert payload["policy"] == "mechanical-only"
            assert payload["strict_target"]["policy"] == "mechanical-only"
        else:
            assert result.returncode == 0, (
                f"amussis {' '.join(argv)} exited {result.returncode}:\n"
                f"{result.stdout}{result.stderr}"
            )

    for argv in ci_commands:
        result = run(argv)
        if argv[0] == "scan":
            assert result.returncode == 0, result.stdout + result.stderr
        else:
            assert result.returncode in {0, 3}, result.stdout + result.stderr
            assert "mechanical-only" in result.stdout + result.stderr

    assert state_path.is_file()
    final_state = read_json(state_path)
    assert final_state["created"] == created, (
        "state was recreated instead of persisting across commands"
    )
    final_history = list(final_state["scan_history"])
    assert final_history[: len(first_history)] == first_history
    assert len(final_history) == len(first_history) + 1
