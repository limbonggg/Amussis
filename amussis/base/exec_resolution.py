"""Resolve tool executables without letting the scanned tree answer.

``shutil.which`` is the wrong lookup for any tool executed with the scan
root as the working directory: on Windows it prepends the current directory
to the search, and ``CreateProcess`` tries the current directory before
``PATH``, so a repository shipping ``ruff.exe`` (or ``git.exe``,
``lint-imports``) at the scan root would have its binary executed. Empty,
``.``, and relative ``PATH`` entries mean "the current directory" to the OS
loader on every platform, which is the same hole without Windows.

:func:`resolve_tool_path` is the replacement: it searches ``PATH`` entries
only, skips every entry that could mean "here", and refuses anything at or
inside the scan root, so a hostile repository can neither plant the binary
nor the directory it is found in. Anything the function cannot reason about
-- an unresolvable root, an entry it cannot stat -- fails closed to ``None``.

Callers that have a ``sys.executable -m`` launcher should still prefer it:
the launcher never consults ``PATH`` at all. Use this helper only for tools
with no module arm (``git``), or as the second choice behind the launcher.

``resolve_tool_path`` may legitimately answer a batch shim (``npx.CMD``)
on Windows. ``CreateProcess`` runs PE images only, so such a shim fails
with ``ERROR_BAD_EXE_FORMAT`` (WinError 193) when passed bare as
``argv[0]``. :func:`prepare_spawn_command` is the spawn-side half of the
contract: every caller that executes a resolved tool passes its argv
through it immediately before spawning. Detected batch shims are
rewritten for ``cmd.exe``; everything else passes through unchanged, so
POSIX behaviour is identical. Timeout/kill semantics stay with callers.
"""

from __future__ import annotations

import ntpath
import os
import subprocess
import sys

__all__ = [
    "CHILD_ENV_SCRUB_KEYS",
    "build_child_env",
    "harden_process_against_environ_readback",
    "prepare_spawn_command",
    "resolve_tool_path",
    "shim_argv",
    "shim_command_line",
]

#: ``prctl`` option making the calling process non-dumpable (Linux).
_PR_SET_DUMPABLE = 4

#: Env keys never handed to a spawned child tool. ``AMUSSIS_REVIEW_ANCHOR_KEY``
#: is the operator-held HMAC anchor for review artifacts: a child tool runs
#: with the scanned repository as its working directory, so a hostile
#: repository's tool config could read the child env and exfiltrate the
#: anchor, enabling forged review artifacts. Exact-name scrub (matched
#: case-insensitively, since Windows env blocks are case-insensitive),
#: NOT prefix: the hermetic sandbox marker and the operator-config
#: override MUST survive into children (only the anchor key above is
#: removed).
CHILD_ENV_SCRUB_KEYS: frozenset[str] = frozenset({"AMUSSIS_REVIEW_ANCHOR_KEY"})

_CHILD_ENV_SCRUB_KEYS_UPPER: frozenset[str] = frozenset(
    key.upper() for key in CHILD_ENV_SCRUB_KEYS
)


def build_child_env(
    overrides: dict[str, str] | None = None,
    *,
    base: dict[str, str] | os._Environ[str] | None = None,
) -> dict[str, str]:
    """Child process env: *base* (or ``os.environ``) plus *overrides*, minus scrub keys.

    Every production spawn builds its child env here so the review anchor
    key never reaches an external tool. The scrub is exact-name (see
    :data:`CHILD_ENV_SCRUB_KEYS`, matched case-insensitively) and runs
    LAST: caller overrides are applied first, then scrub keys are
    stripped from the final env unconditionally, so no caller —
    including one handing in raw ``os.environ`` — can re-add a scrubbed
    key under any casing. Children are untrusted tool processes;
    nothing legitimate needs the anchor key.
    """
    source: dict[str, str] = dict(os.environ if base is None else base)
    if overrides:
        source.update(overrides)
    for key in [
        name for name in source if name.upper() in _CHILD_ENV_SCRUB_KEYS_UPPER
    ]:
        source.pop(key, None)
    return source


def harden_process_against_environ_readback() -> bool:
    """Make this process non-dumpable when a scrub key is in its env.

    Scrubbing child envs (see :func:`build_child_env`) stops passive
    inheritance, but on Linux a spawned tool running as the same user
    can still read the anchor back from ``/proc/<ppid>/environ``.
    Popping ``os.environ`` does not help: the proc file is a snapshot
    of the initial process stack. ``prctl(PR_SET_DUMPABLE, 0)`` makes
    the kernel refuse same-uid non-root readers of this process's
    ``/proc`` entries, closing that readback channel.

    Linux only, deliberately: other platforms have no ``/proc``
    environ file, and this call claims no protection there (macOS
    ``ps eww`` exposes a parent environment in the same class and is
    NOT covered). The debugging tradeoff — same-uid ptrace/core-dump
    access to a non-dumpable process is refused — is paid only when a
    scrub key is actually present, and only in the amussis parent.

    Returns ``True`` when the hardening was applied (idempotent: a
    second call re-applies and returns ``True`` again); ``False`` when
    it is a no-op — non-Linux platform, no scrub key in
    ``os.environ``, or ``prctl`` unavailable/failing. Never raises.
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

    Only absolute ``PATH`` entries are searched: empty entries, ``.``, and
    relative entries all mean "the current directory" to the OS loader, so
    they are skipped on every platform -- not just on Windows, where
    ``shutil.which`` additionally prepends the working directory itself.

    A candidate is refused when it is at or inside *scan_root* after symlink
    resolution, and so is any ``PATH`` entry at or inside *scan_root*: the
    repository owns that tree, so nothing in it is a trustworthy answer.

    *tool* must be a bare command name (``"ruff"``, ``"git"``). Anything
    carrying a directory part, drive syntax, or NUL is rejected: resolving a
    path would let the caller smuggle the scanned tree back into the lookup
    this function exists to prevent.

    *path* overrides ``PATH`` (as in :func:`shutil.which`); ``PATHEXT``
    suffixes are tried when *tool* has no extension, which is what makes the
    Windows ``ruff`` -> ``ruff.exe`` step work -- and what makes it testable
    off Windows by setting ``PATHEXT`` in the environment.

    Returns the candidate spelling (absolute ``PATH entry`` + name), not
    its realpath: multi-call binaries dispatch on ``argv[0]`` basename
    (rustup's ``cargo`` shim is a symlink to ``rustup`` — executing the
    realpath would run ``rustup metadata`` instead of ``cargo metadata``),
    so the judged spelling is returned with the realpath check applied
    to its target. Callers execute exactly the checked string; a symlink
    hop back into the tree is still refused via the realpath test.
    """
    if not _is_bare_name(tool):
        return None
    try:
        if "\x00" in os.fspath(scan_root):
            return None
        root = os.path.realpath(scan_root)
    except (OSError, TypeError, ValueError):
        return None
    search = path if path is not None else os.environ.get("PATH", os.defpath)
    spellings = _candidate_spellings(tool)
    for entry in search.split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        try:
            entry_real = os.path.realpath(entry)
        except (OSError, ValueError):
            continue
        if _at_or_inside(entry_real, root):
            continue
        for spelling in spellings:
            candidate = os.path.join(entry, spelling)
            try:
                if not os.path.isfile(candidate):
                    continue
                if not os.access(candidate, os.X_OK):
                    continue
                resolved = os.path.realpath(candidate)
            except (OSError, ValueError):
                continue
            if _at_or_inside(resolved, root):
                continue
            return os.path.abspath(candidate)
    return None


def _is_bare_name(tool: str) -> bool:
    """True when *tool* is a bare command name rather than a path."""
    if not isinstance(tool, str) or not tool or tool in {".", ".."}:
        return False
    return not any(char in tool for char in ("\x00", "/", "\\", ":"))


def _at_or_inside(candidate_real: str, root_real: str) -> bool:
    """True when resolved *candidate_real* is at or inside *root_real*.

    ``normcase`` makes the comparison case-insensitive where the platform
    is; the separator boundary keeps ``<root>-evil`` from matching ``<root>``.
    """
    candidate = os.path.normcase(candidate_real)
    root = os.path.normcase(root_real)
    if candidate == root:
        return True
    if root.endswith(os.sep):
        return True
    return candidate.startswith(root + os.sep)


def _candidate_spellings(tool: str) -> list[str]:
    """``PATHEXT`` spellings first on Windows, exact name first elsewhere.

    Extensionless is the only executable shape on POSIX, so the bare name
    leads there. On Windows the bare extensionless file is almost never a
    PE image — the Node.js distribution, for example, ships the POSIX
    launcher as ``npx`` beside the executable ``npx.CMD`` — so a bare-first
    order resolves a file ``CreateProcess`` cannot run (WinError 193)
    while the runnable sibling sits unconsidered. Windows therefore tries
    every ``PATHEXT`` spelling first, keeping the bare name as last
    resort for a genuinely extensionless executable.
    """
    if "." in tool:
        return [tool]
    extensions = [
        ext if ext.startswith(".") else f".{ext}"
        for ext in (
            part.strip() for part in os.environ.get("PATHEXT", "").split(";")
        )
        if ext and ext != "."
    ]
    spellings = [f"{tool}{ext}" for ext in extensions]
    if os.name == "nt":
        return [*spellings, tool]
    return [tool, *spellings]


def _is_batch_shim(argv0: str) -> bool:
    """True when *argv0* names a ``.cmd``/``.bat`` batch shim.

    Windows path semantics (``ntpath``) so the probe is correct for
    resolved Windows spellings even when the tests — or this code —
    run on a POSIX host.
    """
    return ntpath.splitext(argv0)[1].lower() in {".cmd", ".bat"}


def shim_command_line(cmd: list[str]) -> str:
    """One raw command line for a ``.cmd``/``.bat`` shim under ``cmd.exe``.

    ``CreateProcess`` runs PE images only; a batch shim (``npx.CMD``)
    fails with ``ERROR_BAD_EXE_FORMAT`` when passed as ``argv[0]``.
    ``cmd.exe /d /s /c`` interprets it instead. The line is passed to
    ``Popen``/``run`` as a *single string* so ``CreateProcess``
    receives it verbatim: a list-form argv would be re-escaped by
    ``list2cmdline``, turning the inner double quotes into ``\\"``
    sequences ``cmd.exe`` does not unescape the same way. The whole
    ``/c`` payload is wrapped in one pair of quotes (the shape
    ``cmd.exe /s`` preserves), and each argument inside is
    ``list2cmdline``-quoted (double quotes) — POSIX ``shlex.quote``
    would single-quote, which ``cmd.exe`` treats literally. The
    resolved shim path stays first — resolution judged that exact
    path outside the scan root; no PATH re-lookup, no ``shell=True``.
    """
    inner = subprocess.list2cmdline(cmd)
    return f'cmd.exe /d /s /c "{inner}"'


def shim_argv(cmd: list[str]) -> list[str]:
    """List-form ``cmd.exe`` wrapper for a batch-shim argv.

    Kept distinct from :func:`shim_command_line` (the raw string the
    real spawn uses) so tests can pin both the argv shape and the
    exact string ``cmd.exe`` receives. Non-shim argv passes through
    unchanged.
    """
    if not cmd:
        return cmd
    if not _is_batch_shim(cmd[0]):
        return cmd
    return ["cmd.exe", "/d", "/s", "/c", subprocess.list2cmdline(cmd)]


def prepare_spawn_command(cmd: list[str]) -> list[str] | str:
    """Return the spawnable form of a resolved-tool argv.

    On Windows, a ``.cmd``/``.bat`` shim (``npx.CMD``, ``tsc.CMD``) is
    rewritten as the single raw ``cmd.exe /d /s /c "..."`` string
    :func:`shim_command_line` builds, because ``CreateProcess``
    cannot execute a batch file directly (WinError 193). Every other
    argv — PE executables, extensionless scripts, module launchers,
    and everything on POSIX — passes through unchanged: the returned
    list is the caller's own object, so POSIX behaviour is invisible
    to the shim. Timeout and process-group/kill semantics stay with
    the caller; this helper only rewrites the command line.
    """
    if os.name != "nt" or not cmd:
        return cmd
    if not _is_batch_shim(cmd[0]):
        return cmd
    return shim_command_line(cmd)
