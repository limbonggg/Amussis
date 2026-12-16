"""Direct-argv execution for C/C++ external tools on Windows.

The shared string runner (:func:`run_tool_result`) tokenizes a command
string, but any shell-metacharacter anywhere in that string routes it
through a shell. On POSIX the shell honours the single-quote dialect
the cxx producers build, so a hostile filename such as
``x&calc.exe&.cpp`` stays one literal argument. ``cmd.exe`` does not
honour single quotes, so the same string would run ``calc.exe``.
This adapter therefore spawns the shared literal-argv runner
(:mod:`amussis.languages._framework.generic_parts.tool_argv`): the tool
is resolved outside the scanned tree, and the list reaches
``CreateProcess`` (via the bounded runner) with no shell parsing the
arguments — for a PE executable an ``&`` inside an argument is data.

The one shell-mediated subcase is a ``.cmd``/``.bat`` shim, which
:func:`prepare_spawn_command` must route through ``cmd.exe``. No
literal-argv guarantee exists there, so a shim invocation whose
arguments carry cmd.exe metacharacters (``& | < > ^ % "`` or CR/LF) is
refused instead of spawned. ``%`` is included because ``cmd.exe``
expands ``%VAR%`` even inside double quotes.
"""

from __future__ import annotations

from amussis.languages._framework.generic_parts.tool_argv import (
    run_tool_argv,
    run_tool_command_argv,
)


def tool_path_arg(filepath: str) -> str:
    """Return a path argv element an external tool cannot parse as an option.

    cppcheck and clang-tidy parse every argv element by prefix, so a scanned
    repository that names a directory or file ``--addon=...`` (or any other
    leading-dash token) would otherwise have that path read as a tool option —
    cppcheck's ``--addon`` runs a Python file. Prefixing ``./`` keeps the
    element a path without changing what the tool analyzes.
    """
    text = str(filepath).replace("\\", "/")
    return f"./{text}" if text.startswith("-") else text


__all__ = ["run_tool_argv", "run_tool_command_argv", "tool_path_arg"]
