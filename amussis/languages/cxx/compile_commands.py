"""Compilation-database loading shared by C/C++ analysis."""

from __future__ import annotations

import json
import os
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CompileCommand:
    """One command with paths resolved relative to its compilation database."""

    source: str
    directory: Path
    arguments: list[str]


def split_command(command: str, *, windows: bool | None = None) -> list[str]:
    r"""Split a shell-style ``command`` string into argv, dropping quotes.

    ``shlex`` in non-POSIX mode keeps surrounding quotes inside the token, which
    produced arguments such as ``"'../src/file space.c'"``.  POSIX mode strips
    them, but treats a backslash as an escape character -- and on Windows a
    backslash is a *path separator*, so a bare POSIX split destroys every
    ``C:\PROGRA~1\...`` path.  Doubling the backslashes first was the previous
    fix; it worked, but it silently corrupted single-quoted arguments (POSIX
    single quotes suppress escape processing, so the doubling was never undone)
    and it corrupted the standard ``\"`` escape CMake writes for MSVC.

    So the backslash is not escaped on Windows at all: ``escape`` is cleared and
    only ``"`` is a quote character.  That fixes the path destruction without
    rewriting anything.

    One case survives that: an apostrophe in a path (``C:\Users\O'Brien\``)
    still opens a POSIX single quote and raises.  Because a compile database with
    one bad entry drops it silently, that input retries with ``'`` demoted to an
    ordinary character.  A command that quotes with ``'`` is balanced and never
    reaches the retry.
    """
    if windows is None:
        windows = os.name == "nt"
    if not windows:
        try:
            return shlex.split(command, posix=True)
        except ValueError:
            lexer = shlex.shlex(command, posix=True)
            lexer.whitespace_split = True
            lexer.quotes = '"'
            return list(lexer)

    def _lex(quotes: str) -> list[str]:
        lexer = shlex.shlex(command, posix=True)
        lexer.whitespace_split = True
        lexer.escape = ""
        lexer.quotes = quotes
        return list(lexer)

    try:
        return _lex("'\"")
    except ValueError:
        return _lex('"')


def _parse_command_tokens(entry: dict[str, Any]) -> list[str]:
    arguments = entry.get("arguments")
    if not isinstance(arguments, list):
        command = entry.get("command")
        arguments = (
            split_command(command)
            if isinstance(command, str) and command.strip()
            else []
        )
    if not all(isinstance(token, str) and "\0" not in token for token in arguments):
        raise ValueError("Compilation arguments must be strings without NUL bytes")
    return arguments


def _read_compile_commands_payload(root: Path) -> list[Any] | None:
    try:
        payload = json.loads((root / "compile_commands.json").read_text())
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, list) else None


def _valid_compile_entry_paths(
    entry: dict[str, Any],
) -> tuple[str, object] | None:
    file_value = entry.get("file")
    directory_value = entry.get("directory")
    if not isinstance(file_value, str) or not file_value.strip():
        return None
    if "\0" in file_value:
        return None
    if isinstance(directory_value, str) and "\0" in directory_value:
        return None
    return file_value, directory_value


def _resolve_entry_directory(directory_value: object, root: Path) -> Path:
    directory = (
        Path(directory_value)
        if isinstance(directory_value, str) and directory_value.strip()
        else root
    )
    if not directory.is_absolute():
        directory = root / directory
    return directory.resolve()


def _absolute_source_path(file_value: str, directory: Path) -> Path:
    source = Path(file_value)
    if not source.is_absolute():
        source = directory / source
    return source


def _compile_command_for_entry(
    entry: dict[str, Any], root: Path
) -> CompileCommand | None:
    paths = _valid_compile_entry_paths(entry)
    if paths is None:
        return None
    file_value, directory_value = paths
    try:
        directory = _resolve_entry_directory(directory_value, root)
        source = _absolute_source_path(file_value, directory)
        arguments = _parse_command_tokens(entry)
        source = source.resolve()
    except (ValueError, OSError):
        return None
    return CompileCommand(str(source), directory, arguments)


def load_compile_commands(path: Path) -> list[CompileCommand]:
    """Read root metadata once; ignore malformed entries without losing peers."""
    root = path.resolve()
    payload = _read_compile_commands_payload(root)
    if payload is None:
        return []
    commands: list[CompileCommand] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        command = _compile_command_for_entry(entry, root)
        if command is not None:
            commands.append(command)
    return commands
