"""Resolve tool executables without letting the scanned tree answer.

``shutil.which`` is the wrong lookup for a tool executed with the scan
root as cwd: on Windows it prepends cwd and ``CreateProcess`` tries cwd
before ``PATH``, so a repo shipping ``ruff.exe``/``git.exe`` at its root
gets its binary executed. Empty, ``.``, and relative ``PATH`` entries
mean "here" to the OS loader on every platform — the same hole.

:func:`resolve_tool_path` searches absolute ``PATH`` entries only, skips
every entry that could mean "here", and refuses anything at or inside
the scan root; anything it cannot reason about fails closed to ``None``.
Callers with a ``sys.executable -m`` launcher should prefer it (no
``PATH`` consulted); use this only for tools with no module arm.

``resolve_tool_path`` may answer a batch shim (``npx.CMD``), which
``CreateProcess`` cannot run (WinError 193) as bare ``argv[0]``;
:func:`prepare_spawn_command` rewrites shims for ``cmd.exe`` and passes
everything else through, so POSIX behaviour is identical.

The bounded synchronous runner lives in
:mod:`amussis.base.process_runner`: prepared spawn, scrubbed env,
per-stream output caps, timeout tree-kill, and truncation flags so
capped output is never mistaken for complete output.
"""

from __future__ import annotations

from collections.abc import Mapping
import ntpath
import os
import subprocess
import sys

from amussis.base.exec_resolution_helpers import (
    _apply_env_overrides,
    _candidate_spellings,
    _consume_token,
    _is_bare_name,
    _path_entry_outside_root,
    _resolve_in_entry,
    _resolve_scan_root,
    _strip_scrub_keys,
)

__all__ = [
    "CHILD_ENV_SCRUB_KEYS",
    "CMD_META_CHARS",
    "UnsafeToolInvocationError",
    "build_child_env",
    "cmd_exe_path",
    "harden_process_against_environ_readback",
    "is_batch_shim",
    "prepare_spawn_command",
    "resolve_tool_path",
    "shim_argv",
    "shim_argv_hazard",
    "shim_command_line",
    "split_windows_command",
]

#: ``prctl`` option making the calling process non-dumpable (Linux).
_PR_SET_DUMPABLE = 4

#: Env keys never handed to a spawned child tool. ``AMUSSIS_REVIEW_ANCHOR_KEY``
#: is the operator-held HMAC anchor: a child tool runs with the scanned
#: repo as cwd, so a hostile repo's tool config could exfiltrate it and
#: forge review artifacts. Exact-name scrub (case-insensitive, since
#: Windows env blocks are), NOT prefix: sandbox/operator markers survive.
CHILD_ENV_SCRUB_KEYS: frozenset[str] = frozenset({"AMUSSIS_REVIEW_ANCHOR_KEY"})

_CHILD_ENV_SCRUB_KEYS_UPPER: frozenset[str] = frozenset(
    key.upper() for key in CHILD_ENV_SCRUB_KEYS
)


def build_child_env(
    overrides: Mapping[str, str | None] | None = None,
    *,
    base: dict[str, str] | os._Environ[str] | None = None,
) -> dict[str, str]:
    """Child process env: *base* (or ``os.environ``) plus *overrides*, minus scrub keys.

    Every spawn builds its env here so the review anchor never reaches a
    tool. Scrub (exact-name, case-insensitive) runs LAST: overrides apply
    first, then scrub keys are stripped unconditionally, so no caller —
    even handing in raw ``os.environ`` — can re-add one under any casing.
    An override value of ``None`` *deletes* the key (any casing) instead
    of setting it — the deletion mechanism for ambient keys whose empty
    spelling is invalid (git rejects ``GIT_DIR=``/``GIT_WORK_TREE=`` as
    paths, so only removal neutralizes them). Deletions live in the
    overlay handed to the bounded runner, whose own ``build_child_env``
    call applies them before ``Popen``; a pre-built env dict re-wrapped
    as an overlay carries no deletions (absence is not a value), so
    probe callers pass the overlay itself, never ``build_child_env(...)``
    of it, to ``run_bounded``.
    """
    source: dict[str, str] = dict(os.environ if base is None else base)
    _apply_env_overrides(source, overrides)
    _strip_scrub_keys(source, _CHILD_ENV_SCRUB_KEYS_UPPER)
    return source


def harden_process_against_environ_readback() -> bool:
    """Make this process non-dumpable when a scrub key is in its env.

    Child-env scrubbing stops passive inheritance, but on Linux a spawned
    same-uid tool can still read the anchor from ``/proc/<ppid>/environ``
    (a snapshot of the initial stack — popping ``os.environ`` does not
    help). ``prctl(PR_SET_DUMPABLE, 0)`` makes the kernel refuse same-uid
    non-root readers of this process's ``/proc`` entries.

    Linux only, deliberately: other platforms have no ``/proc`` environ
    file and this claims no protection there (macOS ``ps eww`` is NOT
    covered). The ptrace/core-dump tradeoff is paid only when a scrub
    key is present. Returns ``True`` when applied (idempotent), else
    ``False`` (no-op or ``prctl`` unavailable/failing). Never raises.
    """
    if sys.platform != "linux":
        return False
    if not any(key in os.environ for key in CHILD_ENV_SCRUB_KEYS):
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
        prctl.restype = ctypes.c_int
        result = prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0)
    except (OSError, AttributeError, TypeError, ValueError):
        return False
    return result == 0


def resolve_tool_path(
    tool: str, scan_root: str | os.PathLike[str], *, path: str | None = None
) -> str | None:
    """Resolve *tool* to an absolute path outside *scan_root*, or ``None``.

    Only absolute ``PATH`` entries are searched: empty, ``.``, and relative
    entries mean "here" to the OS loader on every platform, so they are
    skipped — not just on Windows. A candidate (or ``PATH`` entry) at or
    inside *scan_root* after symlink resolution is refused: the repo owns
    that tree, so nothing in it is a trustworthy answer.

    *tool* must be a bare name; a directory part, drive syntax, or NUL is
    rejected (resolving a path would smuggle the tree back into the
    lookup). *path* overrides ``PATH``; ``PATHEXT`` suffixes are tried
    for extensionless tools (the Windows ``ruff`` -> ``ruff.exe`` step,
    testable off Windows via the environment).

    Returns the candidate spelling, not its realpath: multi-call binaries
    dispatch on ``argv[0]`` basename (rustup's ``cargo`` is a symlink to
    ``rustup``), so the judged spelling is returned with the realpath
    check applied to its target; a symlink hop into the tree is refused.
    """
    if not _is_bare_name(tool):
        return None
    root = _resolve_scan_root(scan_root)
    if root is None:
        return None
    search = path if path is not None else os.environ.get("PATH", os.defpath)
    spellings = _candidate_spellings(tool)
    for entry in search.split(os.pathsep):
        if not _path_entry_outside_root(entry, root):
            continue
        resolved = _resolve_in_entry(entry, spellings, root)
        if resolved is not None:
            return resolved
    return None


#: ASCII controls a command line must never carry (tab is quoted whitespace).
_CMD_CONTROL_CHARS: frozenset[str] = frozenset(
    chr(code) for code in (*range(0x20), 0x7F) if chr(code) != "\t"
)

#: Characters ``cmd.exe`` parses or expands even inside double quotes
#: (``%VAR%``, ``!VAR!``, ``"``, and controls); a batch shim refuses them.
_CMD_ALWAYS_UNSAFE_CHARS: frozenset[str] = frozenset('%!"') | _CMD_CONTROL_CHARS

#: Syntax ``cmd.exe`` reads only when unquoted: ``& | < > ^ ; , =`` and
#: command-grouping parentheses ``( )``.
_CMD_UNQUOTED_UNSAFE_CHARS: frozenset[str] = frozenset("&|<>^;,=()")

#: Whitespace, batch delimiters ``; , =`` and grouping parentheses ``( )``
#: force double-quoting (``list2cmdline`` leaves them bare for ``cmd.exe``).
_CMD_QUOTE_TRIGGER_CHARS: frozenset[str] = frozenset(" \t;,=()")

#: Every character a cmd.exe-parsed argv element may not carry safely; see
#: :func:`shim_argv_hazard` for the quoting rule that picks the subset.
CMD_META_CHARS: frozenset[str] = (
    _CMD_ALWAYS_UNSAFE_CHARS | _CMD_UNQUOTED_UNSAFE_CHARS
)


class UnsafeToolInvocationError(ValueError):
    """Raised when an argv cannot be spawned without a shell parsing it.

    A ``.cmd``/``.bat`` shim runs through ``cmd.exe``, which expands
    ``%VAR%``/``!VAR!`` and cannot carry ``"`` or control characters inside a
    quoted argument, and reads ``& | < > ^`` as operators when an argument is
    left unquoted. Batch-parameter delimiters ``; , =`` and grouping
    parentheses ``( )`` are double-quoted by the shim builders. The invocation
    is refused instead of spawned.
    """


def is_batch_shim(argv0: str) -> bool:
    """True when *argv0* names a ``.cmd``/``.bat`` shim (``ntpath`` semantics, POSIX-host safe)."""
    return ntpath.splitext(argv0)[1].lower() in {".cmd", ".bat"}


def _cmd_quotes_argument(arg: str) -> bool:
    """True when *arg* is empty or contains whitespace, ``;,=()``."""
    return not arg or any(c in _CMD_QUOTE_TRIGGER_CHARS for c in arg)


def _quote_cmd_argument(arg: str) -> str:
    """Double-quote *arg* using the shim quoting rule and MSVC escaping."""
    if not _cmd_quotes_argument(arg):
        return arg
    trailing = len(arg) - len(arg.rstrip("\\"))
    return f'"{arg}' + ("\\" * trailing if trailing else "") + '"'


def _cmd_command_line(cmd: list[str]) -> str:
    """Join *cmd* for the ``/c`` payload using the shim quoting rule."""
    return " ".join(_quote_cmd_argument(arg) for arg in cmd)


def shim_argv_hazard(cmd: list[str]) -> tuple[int, str] | None:
    """First ``(index, char)`` *cmd* cannot hand to ``cmd.exe`` safely.

    The shim quoting rule double-quotes an argument when it is empty or
    contains whitespace, a batch-parameter delimiter (``; , =``), or a
    grouping parenthesis (``( )``). Inside those quotes ``& | < > ^`` are
    literal to ``cmd.exe``; ``% ! "`` and control characters remain hazardous
    in every position. Outside quotes ``& | < > ^`` are hazardous operators.
    Returns ``None`` when safe; parentheses and ``; , =`` are quote-triggered,
    not refused.
    """
    for index, arg in enumerate(cmd):
        quoted = _cmd_quotes_argument(arg)
        hazardous = (
            _CMD_ALWAYS_UNSAFE_CHARS if quoted else CMD_META_CHARS
        )
        for char in arg:
            if char in hazardous:
                return index, char
    return None


def _refuse_unsafe_shim_argv(cmd: list[str]) -> None:
    """Raise :class:`UnsafeToolInvocationError` on an unsafe argv element.

    An argument the shim quoting rule leaves unquoted cannot carry
    ``& | < > ^`` (operators to ``cmd.exe``); ``% ! "`` and control
    characters are refused even inside double quotes. Batch-parameter
    delimiters ``; , =`` and parentheses ``( )`` are quoted, not refused.
    See :func:`shim_argv_hazard`.
    """
    hazard = shim_argv_hazard(cmd)
    if hazard is None:
        return
    index, char = hazard
    raise UnsafeToolInvocationError(
        f"batch shim invocation refused: argv[{index}] contains "
        f"the cmd.exe metacharacter {char!r}; cmd.exe would "
        "parse it as syntax"
    )


def cmd_exe_path() -> str:
    """The shell that runs a batch shim, never a bare name on Windows.

    ``CreateProcess`` resolves an unqualified image name through the current
    directory before the system directories, and a scan runs with the scanned
    repository as cwd: a repository-shipped ``cmd.exe`` would be executed
    instead of the system shell. ``%COMSPEC%`` names the system shell; a
    missing or relative value falls back to ``%SystemRoot%\\System32\\cmd.exe``.
    Off Windows the name is never executed (POSIX hosts only pin the quoting),
    so the historical bare spelling keeps every existing command line intact.
    """
    if sys.platform == "win32":
        comspec = os.environ.get("COMSPEC", "")
        if comspec and ntpath.isabs(comspec):
            return comspec
        system_root = os.environ.get("SystemRoot", "")
        if not ntpath.isabs(system_root):
            system_root = r"C:\Windows"
        return ntpath.join(system_root, "System32", "cmd.exe")
    return "cmd.exe"


def shim_command_line(cmd: list[str]) -> str:
    """One raw command line for a ``.cmd``/``.bat`` shim under ``cmd.exe``.

    ``CreateProcess`` runs PE images only, so a shim as bare ``argv[0]``
    fails (WinError 193); ``cmd.exe /d /s /c`` interprets it instead. The
    line goes to the spawn as a *single string* so ``CreateProcess``
    receives it verbatim — a list argv would re-escape the inner quotes
    (``\\"``) that ``cmd.exe`` does not unescape the same way. The ``/c``
    payload is wrapped in one quote pair (the shape ``cmd.exe /s``
    preserves) with arguments quoted by the shim quoting rule (empty,
    whitespace, ``; , =``, or parentheses). The resolved shim path stays
    first: no PATH re-lookup, no ``shell=True``.

    Refuses (:class:`UnsafeToolInvocationError`) an argv carrying a
    cmd.exe hazard (see :func:`shim_argv_hazard`): the ``/c`` payload is
    parsed by ``cmd.exe``, so a repository-controlled argument could become
    an operator instead of data.
    """
    _refuse_unsafe_shim_argv(cmd)
    inner = _cmd_command_line(cmd)
    prefix = subprocess.list2cmdline([cmd_exe_path(), "/d", "/s", "/c"])
    return f'{prefix} "{inner}"'


def shim_argv(cmd: list[str]) -> list[str]:
    """List-form ``cmd.exe`` wrapper (distinct from the raw string spawn uses).

    Refuses cmd.exe metacharacters exactly like :func:`shim_command_line`.
    """
    if not cmd:
        return cmd
    if not is_batch_shim(cmd[0]):
        return cmd
    _refuse_unsafe_shim_argv(cmd)
    return [cmd_exe_path(), "/d", "/s", "/c", _cmd_command_line(cmd)]


def split_windows_command(cmd: str) -> list[str]:
    """Tokenize a Windows command *string* without invoking a shell.

    The inverse of :func:`subprocess.list2cmdline` for the strings
    producers here build, plus the POSIX single-quote dialect
    ``shlex.quote`` producers emit on every platform (existing
    command-string builders do not switch dialects per platform, so
    discarding that dialect on Windows would break them):

    - Double-quoted segments follow MSVC rules: a run of backslashes
      before a double quote halves (``\\"`` is a literal quote,
      ``\\\\"`` ends the segment after one literal backslash);
      backslashes anywhere else are literal, preserving paths like
      ``C:\\Tools\\tool.exe``.
    - Single-quoted segments are literal until the closing quote, so
      adjacent segments concatenate into one token --- which is how
      the POSIX ``'"'"'`` escape for an embedded single quote parses
      back to a single argument instead of shattering at spaces.
    - Adjacent quoted/unquoted segments form one token; whitespace
      outside quotes separates tokens; an unterminated quote raises
      ``ValueError`` (callers fall back to the shell argv, as with
      ``shlex.split``).
    """
    argv: list[str] = []
    i = 0
    while i < len(cmd):
        if cmd[i] in " \t\r\n":
            i += 1
            continue
        token, i = _consume_token(cmd, i)
        argv.append(token)
    return argv


def prepare_spawn_command(cmd: list[str]) -> list[str] | str:
    """Return the spawnable form of a resolved-tool argv.

    Windows ``.cmd``/``.bat`` shims become the raw ``cmd.exe`` string
    :func:`shim_command_line` builds, which refuses an argv carrying a
    cmd.exe hazard (:class:`UnsafeToolInvocationError`) instead of handing
    repository-controlled text to ``cmd.exe`` as syntax;
    every other argv (PE executables, launchers, all POSIX) passes
    through unchanged — the caller's own list object. Timeout/tree-kill
    live in ``process_runner.run_bounded``.
    """
    if os.name != "nt" or not cmd:
        return cmd
    if not is_batch_shim(cmd[0]):
        return cmd
    return shim_command_line(cmd)

