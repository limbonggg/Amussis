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

from amussis.base.discovery.file_paths import (
    matches_exclusion,
    rel,
    resolve_scan_file,
)
from amussis.base.discovery.source import get_exclusions
from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
    cmd_exe_path,
    prepare_spawn_command,
    resolve_tool_path,
    split_windows_command,
)
from amussis.base.process_runner import DEFAULT_MAX_OUTPUT_BYTES, run_bounded
from amussis.base.tool_execution_policy import (
    TOOL_EXECUTION_REFUSED_KIND,
    tool_execution_refusal,
)
from amussis.languages._framework.generic_parts.parsers import ToolParserError
from amussis.languages._framework.generic_parts.tool_result import (
    ToolRunResult,
    output_preview,
)

SubprocessRun = Callable[..., subprocess.CompletedProcess[str]]
ToolParser = Callable[[str, Path], list[dict] | tuple[list[dict], dict]]

logger = logging.getLogger(__name__)

TOOL_OUTPUT_CAP_REMEDY = (
    "narrow the scan scope or exclude generated files (--exclude/`amussis exclude`) "
    "to reduce the tool's output"
)


def _parser_shape_error(message: str, returncode: int | None) -> ToolRunResult:
    return ToolRunResult(
        entries=[], status="error", error_kind="parser_shape_error",
        message=message, returncode=returncode,
    )


def output_truncated_message(
    *, tool: str = "tool", max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
) -> str:
    """Describe truncated output without hiding the bound or its remedy."""
    return (
        f"{tool} output exceeded the {max_output_bytes}-byte cap and was "
        f"truncated; {TOOL_OUTPUT_CAP_REMEDY}"
    )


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
    state: str | None = None
    i = 0
    while i < len(cmd):
        ch = cmd[i]
        if state == "'":
            if ch == "'":
                state = None
            i += 1
            continue
        if ch == "\\":
            if windows:
                j = i
                while j < len(cmd) and cmd[j] == "\\":
                    j += 1
                if j < len(cmd) and cmd[j] == '"':
                    if (j - i) % 2 == 0:
                        state = None if state == '"' else '"'
                    i = j + 1
                else:
                    i = j
            else:
                i += 2
            continue
        if state == '"':
            if ch == '"':
                state = None
            elif not windows and ch in "$`":
                return True
            i += 1
            continue
        if ch in _UNQUOTED_META_CHARS:
            return True
        if ch in "\"'":
            state = ch
        i += 1
    return False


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
    try:
        argv = _split_command_string(cmd)
    except ValueError:
        return None
    if argv and _is_running_interpreter(argv[0]):
        return argv
    return None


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
    try:
        argv = _split_command_string(cmd)
    except ValueError:
        return _shell_argv(cmd)
    if argv:
        root: Path | str = scan_root if scan_root is not None else os.getcwd()
        resolved = resolve_tool_path(argv[0], root)
        if resolved:
            argv = [resolved, *argv[1:]]
        elif scan_root is not None and _is_bare_name(argv[0]):
            return ["__amussis_unresolvable__", *argv]
    return argv if argv else _shell_argv(cmd)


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
    if scan_root is None:
        return _shell_argv(cmd)
    stripped = cmd.lstrip()
    if not stripped or stripped.startswith(("/", "\\")):
        return _shell_argv(cmd)
    parts = stripped.split(None, 1)
    first = parts[0]
    if not _is_bare_name(first):
        return _shell_argv(cmd)
    resolved = resolve_tool_path(first, scan_root)
    if not resolved:
        return [_UNRESOLVABLE_MARKER, first]
    quoted = f'"{resolved}"' if os.name == "nt" else shlex.quote(resolved)
    rewritten = quoted + (" " + parts[1] if len(parts) > 1 else "")
    return _shell_argv(rewritten)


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
    refusal = tool_execution_refusal(capabilities)
    if refusal is not None:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind=TOOL_EXECUTION_REFUSED_KIND,
            message=refusal,
        )
    runner = run_subprocess or run_bounded
    argv = resolve_command_argv(cmd, scan_root=path)
    if argv and argv[0] == _UNRESOLVABLE_MARKER:
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="tool_not_found",
            message=f"tool {argv[1] if len(argv) > 1 else cmd!r} not found outside the scanned tree",
        )
    try:
        result = runner(
            prepare_spawn_command(argv),
            shell=False,
            cwd=str(path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            env=build_child_env(),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        error_kind = (
            "tool_not_found"
            if isinstance(exc, FileNotFoundError)
            else "tool_timeout"
        )
        return ToolRunResult(
            entries=[], status="error", error_kind=error_kind, message=str(exc),
        )
    except UnsafeToolInvocationError as exc:
        return ToolRunResult(
            entries=[], status="error", error_kind="unsafe_tool_invocation",
            message=f"{exc}; use a native executable instead of a .cmd/.bat shim",
        )
    if getattr(result, "truncated", False):
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="output_truncated",
            message=output_truncated_message(),
            returncode=result.returncode,
        )
    stdout = result.stdout or ""
    stderr = result.stderr or ""
    parse_input = stdout if stdout.strip() else (stdout + stderr)
    combined = stdout + stderr
    if not combined.strip():
        if result.returncode not in (0, None):
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_no_output",
                message=f"tool exited with code {result.returncode} and produced no output",
                returncode=result.returncode,
            )
        return ToolRunResult(
            entries=[],
            status="empty",
            returncode=result.returncode,
        )
    try:
        parsed: object = parser(parse_input, path)
    except ToolParserError as exc:
        logger.debug("Parser decode error for tool output: %s", exc)
        preview = output_preview(combined)
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_error",
            message=f"{exc}" + (f": {preview}" if preview else ""),
            returncode=result.returncode,
        )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        logger.debug("Skipping tool output due to parser exception: %s", exc)
        preview = output_preview(combined)
        return ToolRunResult(
            entries=[],
            status="error",
            error_kind="parser_exception",
            message=f"{exc}" + (f": {preview}" if preview else ""),
            returncode=result.returncode,
        )
    meta: dict | None = None
    parsed_entries = parsed
    rc = result.returncode
    if isinstance(parsed, tuple):
        if (
            len(parsed) != 2
            or not isinstance(parsed[0], list)
            or not isinstance(parsed[1], dict)
        ):
            return _parser_shape_error(
                "parser returned invalid (entries, meta) tuple", rc
            )
        parsed_entries = parsed[0]
        meta = dict(parsed[1])

    if not isinstance(parsed_entries, list):
        return _parser_shape_error("parser returned non-list output", rc)
    if not all(isinstance(entry, dict) for entry in parsed_entries):
        return _parser_shape_error("parser returned non-object entries", rc)
    if not parsed_entries:
        if result.returncode not in (0, None):
            preview = output_preview(combined)
            return ToolRunResult(
                entries=[],
                status="error",
                error_kind="tool_failed_unparsed_output",
                message=(
                    f"tool exited with code {result.returncode} and produced no parseable entries"
                    + (f": {preview}" if preview else "")
                ),
                # Parser meta must survive here too: tuple parsers use it
                # for failure attribution even when no entries parsed.
                meta=meta,
                returncode=result.returncode,
            )
        return ToolRunResult(
            entries=[],
            status="empty",
            meta=meta,
            returncode=result.returncode,
        )
    exclusions = get_exclusions()
    if exclusions:
        parsed_entries = [
            entry
            for entry in parsed_entries
            if not any(
                matches_exclusion(
                    rel(resolve_scan_file(entry["file"], scan_root=path)), exclusion
                )
                for exclusion in exclusions
            )
        ]
    return ToolRunResult(
        entries=parsed_entries,
        status="ok" if parsed_entries else "empty",
        meta=meta,
        returncode=result.returncode,
    )


__all__ = [
    "SubprocessRun",
    "ToolRunResult",
    "output_truncated_message",
    "python_module_launcher",
    "resolve_command_argv",
    "run_tool_result",
]
