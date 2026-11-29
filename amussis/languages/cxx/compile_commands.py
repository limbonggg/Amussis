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


def _split_command(command: str, *, windows: bool | None = None) -> list[str]:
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
            # Same tolerance as the Windows retry below: one unbalanced quote
            # (usually an apostrophe in a path) must not silently discard a
            # real source file from the database. Demote `'` to an ordinary
            # character for that input only; backslash escapes still apply.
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
        # An unpaired apostrophe (a path like ``C:\Users\O'Brien\``) makes POSIX
        # shlex treat it as an unterminated single quote. Demote ``'`` to an
        # ordinary character for that input only; a command that uses ``'``
        # legitimately for quoting is balanced and never reaches this branch.
        return _lex('"')


def _parse_command_tokens(entry: dict[str, Any]) -> list[str]:
    arguments = entry.get("arguments")
    if not isinstance(arguments, list):
        command = entry.get("command")
        arguments = (
            _split_command(command)
            if isinstance(command, str) and command.strip()
            else []
        )
    if not all(isinstance(token, str) and "\0" not in token for token in arguments):
        raise ValueError("Compilation arguments must be strings without NUL bytes")
    return arguments


def load_compile_commands(path: Path) -> list[CompileCommand]:
    """Read root metadata once; ignore malformed entries without losing peers."""
    root = path.resolve()
    try:
        payload = json.loads((root / "compile_commands.json").read_text())
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return []
    if not isinstance(payload, list):
        return []

    commands: list[CompileCommand] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        file_value = entry.get("file")
        directory_value = entry.get("directory")
        if not isinstance(file_value, str) or not file_value.strip():
            continue
        # ``Path`` accepts NUL bytes on Windows, so the platform cannot be
        # relied on to reject them (on POSIX ``resolve()`` happens to raise).
        if "\0" in file_value or (
            isinstance(directory_value, str) and "\0" in directory_value
        ):
            continue
        try:
            directory = (
                Path(directory_value)
                if isinstance(directory_value, str) and directory_value.strip()
                else root
            )
            if not directory.is_absolute():
                directory = root / directory
            directory = directory.resolve()
            source = Path(file_value)
            if not source.is_absolute():
                source = directory / source
            arguments = _parse_command_tokens(entry)
            commands.append(CompileCommand(str(source.resolve()), directory, arguments))
        except (ValueError, OSError):
            continue
    return commands
