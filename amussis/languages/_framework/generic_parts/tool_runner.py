"""External command execution helpers for generic language plugins."""

from __future__ import annotations

import logging
import ntpath
import os
import shlex
import subprocess  # nosec B404
import sys
from collections.abc import Callable
from pathlib import Path

from amussis.base.exec_resolution import (
    build_child_env,
    cmd_exe_path,
    prepare_spawn_command,
    resolve_tool_path,
    split_windows_command,
)
from amussis.base.process_runner import run_bounded
from amussis.languages._framework.generic_parts.tool_result import ToolRunResult
from amussis.languages._framework.generic_parts.tool_runner_steps import (
    TOOL_OUTPUT_CAP_REMEDY,
    execute_tool_command,
    interpret_tool_run,
    output_truncated_message,
    policy_refusal_result,
    unresolvable_tool_result,
)

SubprocessRun = Callable[..., subprocess.CompletedProcess[str]]
ToolParser = Callable[[str, Path], list[dict] | tuple[list[dict], dict]]

logger = logging.getLogger(__name__)


def _shell_argv(cmd: str) -> list[str]:
    """Return a platform-appropriate shell argv for shell-meta commands.

    The Windows shell is resolved to the system ``cmd.exe``: a bare name is
    looked up in the scanned repository (the child cwd) first, which would
    run a repository-shipped binary. No ``shell=True`` is involved.
    """
    if os.name == "nt":
        return [cmd_exe_path(), "/d", "/s", "/c", cmd]
    return ["/bin/sh", "-c", cmd]


def _split_command_string(cmd: str) -> list[str]:
    """Tokenize a command string for this platform, without a shell.

    POSIX uses ``shlex.split``; Windows uses
    :func:`amussis.base.exec_resolution.split_windows_command`, which
    also understands the POSIX single-quote dialect existing
    producers build on every platform (``shlex.split(posix=False)``
    shattered those at embedded single quotes).
    """
    if os.name == "nt":
        return split_windows_command(cmd)
    return shlex.split(cmd)


def _is_running_interpreter(candidate: str) -> bool:
    """True only for a non-bare path naming this process's interpreter.

    A bare ``python`` never qualifies: under a scan-root cwd on
    Windows that spelling can be a repo-planted binary, so it keeps
    the resolve-or-refuse handling below untouched.
    """
    if not candidate or _is_bare_name(candidate):
        return False
    target = sys.executable
    if not target:
        return False

    def forms(value: str) -> set[str]:
        # ntpath forms only on Windows: off Windows they would let a
        # backslash-spelled string impersonate a POSIX executable
        # path (ntpath turns '\\' into '/'), so POSIX verification
        # stays POSIX-only.
        result = {os.path.normcase(os.path.normpath(value))}
        if os.name == "nt":
            result.add(ntpath.normcase(ntpath.normpath(value)))
        return result

    return bool(forms(candidate) & forms(target))


_UNQUOTED_META_CHARS = frozenset("|&;<>()$`\n")


def _find_closing_single_quote(cmd: str, start: int) -> int:
    """Index just past the closing ``'`` at/after *start*, else ``len(cmd)``."""
    end = cmd.find("'", start)
    return len(cmd) if end < 0 else end + 1


def _skip_windows_backslash_run(
    cmd: str, index: int, quote: str | None
) -> tuple[int, str | None]:
    """Consume a Windows backslash run and the quote it may precede.

    An even-length run before ``"`` toggles the quote state; an
    odd-length run escapes the quote and leaves the state unchanged.
    Either way the quote is consumed. Any other following character is
    left for the caller to handle.
    """
    end = index
    while end < len(cmd) and cmd[end] == "\\":
        end += 1
    if end >= len(cmd) or cmd[end] != '"':
        return end, quote
    if (end - index) % 2 == 0:
        quote = None if quote == '"' else '"'
    return end + 1, quote


def _scan_double_quoted(
    cmd: str, start: int, windows: bool
) -> tuple[int, bool]:
    """Scan a double-quoted segment starting just past its opening quote.

    Returns ``(next_index, has_meta)`` where *next_index* is just past the
    closing quote, or ``len(cmd)`` when unterminated. On POSIX a ``$`` or
    backtick inside double quotes is expanded by a shell, so it counts as
    meta; on Windows the backslash-run rule matches
    :func:`split_windows_command`.
    """
    i = start
    while i < len(cmd):
        ch = cmd[i]
        if ch == "\\":
            if not windows:
                i += 2
                continue
            i, quote = _skip_windows_backslash_run(cmd, i, '"')
            if quote is None:
                return i, False
            continue
        if ch == '"':
            return i + 1, False
        if not windows and ch in "$`":
            return i, True
        i += 1
    return i, False


def _scan_unquoted_backslash(
    cmd: str, index: int, windows: bool
) -> tuple[int, bool]:
    """Advance past an unquoted backslash escape.

    On Windows an even backslash run before ``"`` opens a double-quoted
    segment, which is scanned to its close here; the returned flag
    reports a shell metacharacter found inside it.
    """
    if not windows:
        return index + 2, False
    end, quote = _skip_windows_backslash_run(cmd, index, None)
    if quote is None:
        return end, False
    return _scan_double_quoted(cmd, end, windows)


def _scan_quote_or_escape(
    cmd: str, index: int, windows: bool
) -> tuple[int, bool]:
    """Scan the quote or backslash starting at an unquoted *index*."""
    ch = cmd[index]
    if ch == "'":
        return _find_closing_single_quote(cmd, index + 1), False
    if ch == '"':
        return _scan_double_quoted(cmd, index + 1, windows)
    return _scan_unquoted_backslash(cmd, index, windows)


def _has_unquoted_shell_meta(cmd: str) -> bool:
    """True when a shell metacharacter sits outside any quoted segment.

    Mirrors the tokenizer's quote states for this platform. On POSIX,
    ``$``/backtick inside double quotes also count (a shell would
    expand them there, so the string is not a plain argv); inside
    single quotes, or after a POSIX backslash escape, metachars are
    literal data. On Windows, double-quote segments follow the same
    backslash-run rule as :func:`split_windows_command`.
    """
    windows = os.name == "nt"
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if ch in _UNQUOTED_META_CHARS:
            return True
        if ch in "\"'\\":
            i, has_meta = _scan_quote_or_escape(cmd, i, windows)
            if has_meta:
                return True
            continue
        i += 1
    return False


def _tokenize_command(cmd: str) -> list[str] | None:
    """Tokenize *cmd* without a shell, or ``None`` when quotes are malformed."""
    try:
        return _split_command_string(cmd)
    except ValueError:
        return None


def _direct_interpreter_argv(cmd: str) -> list[str] | None:
    """Direct argv for a running-interpreter invocation, else ``None``.

    Producers build e.g. ``'<python>' -P -c '<code with ; and ()>'``
    with ``shlex.quote`` on every platform. The payload's shell
    metacharacters are data inside the quoted argument, not shell
    syntax: routing the string through ``/bin/sh`` happened to work
    on POSIX, but ``cmd.exe`` cannot parse that dialect on Windows
    and corrupts the ``-c`` argument. A verified interpreter path
    (see :func:`_is_running_interpreter`) therefore tokenizes to a
    direct argv and never reaches a shell; every other command keeps
    the existing shell-meta routing unchanged. An *unquoted*
    metacharacter anywhere (``2>&1``, ``|``, ``$(...)``) means the
    string really is a shell command, so it falls through to that
    routing instead of becoming literal interpreter arguments.
    """
    if _has_unquoted_shell_meta(cmd):
        return None
    argv = _tokenize_command(cmd)
    if argv and _is_running_interpreter(argv[0]):
        return argv
    return None


def _resolve_argv0(argv: list[str], scan_root: Path | str | None) -> list[str]:
    """Resolve a bare ``argv[0]`` outside *scan_root*, failing closed when asked.

    With *scan_root* omitted the executed path is judged against the
    process cwd. With *scan_root* set, a bare name that does not resolve
    outside the tree keeps its bare spelling so ``run_tool_result`` can
    refuse it as ``tool_not_found``: on Windows ``CreateProcess`` tries
    the cwd (the scanned root) before ``PATH``.
    """
    root: Path | str = scan_root if scan_root is not None else os.getcwd()
    resolved = resolve_tool_path(argv[0], root)
    if resolved:
        return [resolved, *argv[1:]]
    if scan_root is not None and _is_bare_name(argv[0]):
        return [_UNRESOLVABLE_MARKER, *argv]
    return argv


def resolve_command_argv(
    cmd: str, *, scan_root: Path | str | None = None
) -> list[str]:
    """Return argv for subprocess.run without relying on shell=True.

    A bare ``argv[0]`` is resolved through
    :func:`amussis.base.exec_resolution.resolve_tool_path` against
    *scan_root* on every platform — never ``shutil.which``, which on
    Windows prepends the cwd (the scanned root) and lets a repo-shipped
    ``cargo.exe``/``cppcheck.exe`` at the root win. When *scan_root* is
    omitted the executed path is judged against the process cwd, so the
    no-root form still refuses cwd-relative hits. When *scan_root* is
    set and ``argv[0]`` is a bare name that does not resolve outside
    the tree, the bare name is kept and ``run_tool_result`` refuses it
    as ``tool_not_found`` without executing: on Windows ``CreateProcess``
    tries the cwd (the scanned root) before ``PATH``, so executing a
    bare unresolvable name would run a repo-planted binary.

    A verified running-interpreter invocation (non-bare
    ``sys.executable`` path, quoted or not) is returned as direct
    argv before the shell-meta check: its ``-c`` payload is data,
    and a shell cannot parse the POSIX-quoted strings producers
    build for it on Windows. This changes nothing for any other
    command, bare names included.
    """
    interpreter_argv = _direct_interpreter_argv(cmd)
    if interpreter_argv is not None:
        return interpreter_argv
    if _has_unquoted_shell_meta(cmd):
        return _resolve_shell_command(cmd, scan_root)
    argv = _tokenize_command(cmd)
    if not argv:
        return _shell_argv(cmd)
    return _resolve_argv0(argv, scan_root)


def _shell_leading_token(cmd: str) -> tuple[str, str] | None:
    """Return the leading bare token and remainder of a shell-meta command.

    Returns ``None`` when the command is empty or its leading token is a
    path, in which case the historical shell argv is kept unchanged.
    """
    stripped = cmd.lstrip()
    if not stripped or stripped.startswith(("/", "\\")):
        return None
    parts = stripped.split(None, 1)
    first = parts[0]
    if not _is_bare_name(first):
        return None
    remainder = parts[1] if len(parts) > 1 else ""
    return first, remainder


def _rewrite_shell_command(cmd: str, scan_root: Path | str) -> list[str] | None:
    """Rewrite a shell-meta command's leading bare tool outside *scan_root*.

    Returns the rewritten shell argv, or ``None`` when the leading token
    is not a bare name and the historical shell argv must be kept.
    """
    leading = _shell_leading_token(cmd)
    if leading is None:
        return None
    first, remainder = leading
    resolved = resolve_tool_path(first, scan_root)
    if not resolved:
        return [_UNRESOLVABLE_MARKER, first]
    quoted = f'"{resolved}"' if os.name == "nt" else shlex.quote(resolved)
    rewritten = f"{quoted} {remainder}" if remainder else quoted
    return _shell_argv(rewritten)


def _resolve_shell_command(
    cmd: str, scan_root: Path | str | None
) -> list[str]:
    """Resolve a shell-meta command's leading bare tool outside the tree.

    Third-party tool specs may ship shell-meta commands like
    ``find . -name '*.sh' | xargs shellcheck -f gcc 2>/dev/null``; built-in
    adapters avoid shell metacharacters. The shell metachars route such
    specs through ``/bin/sh -c`` (``cmd.exe /c``) with cwd at the scan
    root, where a planted ``find.exe``/``xargs.exe`` would still win.
    Rewrite the leading bare token to its resolved absolute path before
    handing the string to the shell; a bare leading token that does not
    resolve outside *scan_root* fails closed to the unresolvable marker
    (``run_tool_result`` reports tool_not_found without executing). Commands
    whose leading token is a path, or with no scan root, keep the historical
    shell argv.

    A quoted running-interpreter path is not an ordinary bare token
    for this rewrite: whitespace-splitting it would sever a spaced
    path and misjudge it as bare/non-bare, so a verified interpreter
    invocation returns direct argv here as well (defense in depth
    for direct callers of this helper).
    """
    interpreter_argv = _direct_interpreter_argv(cmd)
    if interpreter_argv is not None:
        return interpreter_argv
    if scan_root is not None:
        rewritten = _rewrite_shell_command(cmd, scan_root)
        if rewritten is not None:
            return rewritten
    return _shell_argv(cmd)


def is_unresolvable_argv(argv: list[str]) -> bool:
    """True when *argv* is the fail-closed unresolvable marker.

    Direct callers of :func:`resolve_command_argv` (generic fixer,
    cargo metadata) must check this before invoking a runner: the
    marker is a bare name that ``CreateProcess`` would resolve
    cwd-first on Windows, so executing it would run a planted binary.
    """
    return bool(argv) and argv[0] == _UNRESOLVABLE_MARKER


def _is_bare_name(name: str) -> bool:
    return bool(name) and not any(c in name for c in ("/", "\\", "\x00", ":"))


_UNRESOLVABLE_MARKER = "__amussis_unresolvable__"


def python_module_launcher(module: str) -> list[str]:
    """argv prefix that runs an installed *module* under this interpreter.

    ``python -m`` puts the current directory first on ``sys.path``, and every
    caller of this helper runs the tool with ``cwd`` set to the *scanned*
    project root. A repository that ships ``<module>.py`` (or a ``<module>/``
    package) at its root was therefore *imported and executed* by the scan
    instead of the installed tool: arbitrary code execution from repository
    content, reachable from a plain clone with no flag and no trust prompt.
    ``-P`` (Python 3.11+, the floor declared in ``pyproject.toml``) keeps the
    current directory off ``sys.path`` while leaving ``PYTHONPATH`` and
    site-packages resolution alone, so a venv-local install is still found.

    Use this for every ``python -m <third-party tool>`` launch. A module that
    is *meant* to resolve from the project (``-m amussis``) is not a tool
    launch and does not belong here.
    """
    return [sys.executable, "-P", "-m", module]


def run_tool_result(
    cmd: str,
    path: Path,
    parser: ToolParser,
    *,
    run_subprocess: SubprocessRun | None = None,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
) -> ToolRunResult:
    """Run an external tool and parse its output with explicit failure status.

    *capabilities* is the tool's declared execution capabilities (see
    ``amussis.base.tool_execution_policy``). In ``--untrusted-project``
    mode a missing/invalid declaration or a capability the operator did
    not allow refuses here — immediately before any invocation, and
    equally when *run_subprocess* is an injected fake runner, so tests
    cannot bypass the consent gate by injecting a runner. Trusted mode
    is unchanged (the gate always passes).
    """
    refusal = policy_refusal_result(capabilities)
    if refusal is not None:
        return refusal
    runner = run_subprocess or run_bounded
    argv = resolve_command_argv(cmd, scan_root=path)
    if is_unresolvable_argv(argv):
        return unresolvable_tool_result(argv, cmd)
    outcome = execute_tool_command(
        runner,
        argv,
        path,
        prepare_spawn=prepare_spawn_command,
        build_env=build_child_env,
    )
    if isinstance(outcome, ToolRunResult):
        return outcome
    return interpret_tool_run(outcome, parser, path, log=logger)


__all__ = [
    "SubprocessRun",
    "ToolRunResult",
    "output_truncated_message",
    "python_module_launcher",
    "resolve_command_argv",
    "run_tool_result",
]
