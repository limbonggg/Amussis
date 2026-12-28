"""Hermeticity for the ``.amussis`` state directory.

The state directory is where the CLI keeps mutable user state: ``plan.json``
(the work queue), ``progression.jsonl`` (lifecycle history), ``state-*.json``,
``query.json``, ``config.json``, ``project_policy.json`` and the
``triage_runs`` / ``review_packets`` artifact trees.  Every one of them is
resolved from ``get_project_root() / ".amussis"``, so a test that drives a
command entry point without opting into
:func:`amussis.conftest.set_project_root` writes the developer's own
artifacts.

Measured before this module existed (``pytest amussis/tests`` on a clean
checkout): 25 test modules, 570 write events into the real ``.amussis/`` --
``plan.lock``, ``progression.jsonl`` and ``query.json``.  One such run already
destroyed a developer's real plan.

Two layers, deliberately
------------------------
1. :func:`install_state_sandbox` (prevention) rebinds the *path resolvers* that
   name the state directory to wrappers that read the active sandbox.
2. :func:`install_state_write_guard` (verification) turns any remaining write
   into the real directory into an immediate, attributable test failure.  A
   path seam only covers the sites someone registered; the guard also covers
   sites built inline from a caller-supplied root, and any new one added later.

Accepted residuals (deliberate, not oversights)
----------------------------------------------
The audit-hook layer cannot see writes that never emit an audit event:
``os.write``/``os.pwrite`` on an already-open descriptor, ``mmap`` mutation
of a writable mapping, and C-level ``open``/``write`` calls (``ctypes``
``libc.open``, native detector libraries such as tree-sitter).  A descriptor
opened for the real state directory *while the guard was inactive* (before
``pytest_configure``, in a thread that outlived its test, or from a module
imported before the guard installed) likewise stays writable through those
channels.  ``os.ftruncate`` on such a descriptor *is* caught: its audit event
carries only the integer fd, which :func:`_guard_target` resolves through
``/proc/self/fd`` (or ``/dev/fd``) instead of waving integer paths through.
Subprocess children are guarded at spawn time (see :func:`_audit_hook` and
``_spawned_child_is_unsafe``): a Python child launching amussis code (or an
arbitrary ``-c`` probe) whose effective working directory or
``AMUSSIS_ROOT`` resolves inside this checkout must carry an *explicit*
``AMUSSIS_TEST_SANDBOX_DIR`` marker (``env=...`` via
:func:`child_sandbox_env`), or the spawn itself fails the test.  ``env=None``
inheritance never attests safety.
Non-Python tools (``git``, ``cargo``) and children rooted in a test's own
``tmp_path`` are unaffected.  A child that deliberately re-roots itself into
the checkout after a clean spawn, or a native binary, remains outside the
guard -- the spawn check closes the inherited-cwd class, not a determined
escape.

Why not re-root ``get_project_root()``
--------------------------------------
Re-rooting it re-roots *reads* as well: ``rel()``, ``resolve_scan_file()`` and
discovery would treat the real checkout as out-of-tree.  That is the measured
failure mode of exporting ``AMUSSIS_ROOT`` (58 failures across 23 modules),
and it breaks the architecture ratchets and ``test_bundled_sync``, which
legitimately assert on the real tree.  Moving only the state-directory
resolvers leaves ``get_project_root()`` honest.
"""

from __future__ import annotations

import contextvars
import functools
import os
import sys
import traceback
from pathlib import Path
from typing import Any

from amussis.base.discovery import paths

REPO_ROOT = Path(__file__).resolve().parents[2]

REPO_STATE_DIR = (REPO_ROOT / ".amussis").resolve()

REPO_STATE_DIR_LINK = REPO_ROOT / ".amussis"

STATE_PATH_RESOLVERS: tuple[tuple[str, str], ...] = (
    ("amussis.engine._state.schema", "get_state_dir"),
    ("amussis.base.search.query_paths", "query_file_path"),
    ("amussis.base.config.paths", "_default_config_file"),
    ("amussis.base.config.dimension_trust", "project_dimensions_path"),
    ("amussis.engine._plan.policy.project", "_default_policy_path"),
    ("amussis.intelligence.review.runtime.paths", "review_packet_dir"),
    ("amussis.intelligence.review.runtime.paths", "blind_packet_path"),
    ("amussis.intelligence.review.runtime.paths", "subagent_runs_dir"),
    ("amussis.intelligence.review.runtime.paths", "external_session_root"),
)

STATE_ROOT_MODULES: tuple[str, ...] = (
    "amussis.app.commands.helpers.state",
    "amussis.app.commands.helpers.by_language",
    "amussis.languages._framework.registry.discovery",
)

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

#: Effective sandbox for the *current context*.  A plain module global made
#: worker threads read whichever test happened to run last: a lazy thread
#: submitted by test A but executed during test B silently wrote into B's
#: sandbox (and any violation named B).  A ``ContextVar`` lets a thread that
#: inherits its submitter's context (``copy_context``, ``ThreadPoolExecutor``
#: via ``ctx.run``) keep A's sandbox, while a thread spawned without a copied
#: context sees the session sandbox instead of a sibling test's.  The
#: module-global fallback below stays the single-writer record for contexts
#: that never set the var (collection, between tests).
_SANDBOX_STATE_DIR_VAR: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "amussis_sandbox_state_dir", default=None
)

#: Last value written through the public activate/deactivate API.  Kept in
#: sync with the ContextVar by those functions so code that reads the sandbox
#: outside any ``set`` (and the conftest session bookkeeping) still works.
_SANDBOX_STATE_DIR: Path | None = None

_SESSION_STATE_DIR: Path | None = None

#: Environment marker propagated to subprocess children.  ``pytest_configure``
#: exports it (via :func:`child_sandbox_env`) so every child interpreter
#: inherits the sandbox; the spawn-time audit check refuses an in-tree Python
#: child whose effective environment lacks it.  The leading ``AMUSSIS_TEST_``
#: prefix keeps it out of production's ``AMUSSIS_*`` control surface (and thus
#: out of ``conftest._HOSTILE_ENV``): it is consumed only by this test helper.
SANDBOX_ENV_MARKER = "AMUSSIS_TEST_SANDBOX_DIR"

_GUARD_INSTALLED = False
_GUARD_ACTIVE = False
_CURRENT_TEST = "<collection>"

_SANDBOXED_RESOLVERS: set[tuple[str, str]] = set()
_SANDBOXED_ROOT_MODULES: set[str] = set()

def _current_sandbox() -> Path | None:
    """Sandbox for the current context, falling back to the module record."""
    value = _SANDBOX_STATE_DIR_VAR.get()
    if value is not None:
        return value
    return _SANDBOX_STATE_DIR


def _set_sandbox(value: Path | None) -> None:
    """Record *value* in both the ContextVar and the module fallback."""
    global _SANDBOX_STATE_DIR
    _SANDBOX_STATE_DIR = value
    _SANDBOX_STATE_DIR_VAR.set(value)


def _relocating(original: Any) -> Any:
    """Wrap a state-path resolver so this checkout's result moves to the sandbox.

    A result outside the real state directories -- an explicit ``--state`` path,
    a test's own override, a ``tmp_path`` project root -- is returned untouched,
    which keeps ``set_project_root`` tests resolving inside their own root.  The
    sandbox is read per call, so one wrapper serves every test in the process.
    """

    def relocated(*args: Any, **kwargs: Any) -> Any:
        resolved = original(*args, **kwargs)
        sandbox = _current_sandbox()
        if sandbox is None or not isinstance(resolved, Path):
            return resolved
        try:
            absolute = resolved.resolve()
        except (OSError, RuntimeError):
            return resolved
        for state_dir in _state_dirs():
            if absolute.is_relative_to(state_dir):
                return sandbox / absolute.relative_to(state_dir)
        return resolved

    return functools.wraps(original)(relocated)

def _rebind_everywhere(original: Any, replacement: Any) -> int:
    """Rebind every module attribute that holds *original*, under any name.

    ``from x import f`` copies the reference, and so does
    ``from x import f as _f``.  Keying on the attribute *name* only catches the
    first form: a module importing ``blind_packet_path as _blind_packet_path``
    keeps calling the real function under the name-keyed rebind.  Matching on
    identity alone covers every alias.

    Rebinding the *definition* module is intentional and safe: the wrapper
    closes over ``original``, so ``wrapper()`` calls the real function, not
    itself.  It also means modules imported *after* this runs pick up the
    wrapper from the definition site, which is why this only has to happen
    once per process -- a per-test sweep would strand a mid-test import on a
    previous test's wrapper.
    """
    patched = 0
    for module in list(sys.modules.values()):
        namespace = getattr(module, "__dict__", None)
        if not isinstance(namespace, dict):
            continue
        for attribute, value in list(namespace.items()):
            if value is not original:
                continue
            try:
                setattr(module, attribute, replacement)
            except (AttributeError, TypeError):
                continue
            patched += 1
    return patched

def _import(module_name: str) -> Any:
    return __import__(module_name, fromlist=["_"])

def install_state_sandbox() -> None:
    """Rebind the state-directory resolvers to sandbox-aware wrappers.

    Idempotent; the wrappers are inert until :func:`activate_state_sandbox`
    names a sandbox, so a process that never runs a test is unaffected.
    """
    for module_name, attribute in STATE_PATH_RESOLVERS:
        if (module_name, attribute) in _SANDBOXED_RESOLVERS:
            continue
        module = _import(module_name)
        original = getattr(module, attribute, None)
        if original is None:
            raise RuntimeError(
                f"{module_name}.{attribute} is gone; the state-directory sandbox "
                "in amussis/tests/_hermetic_state.py would silently stop "
                "isolating tests -- update STATE_PATH_RESOLVERS"
            )
        if _rebind_everywhere(original, _relocating(original)) == 0:
            raise RuntimeError(
                f"{module_name}.{attribute} could not be rebound; the "
                "state-directory sandbox would silently stop isolating tests"
            )
        _SANDBOXED_RESOLVERS.add((module_name, attribute))

    for module_name in STATE_ROOT_MODULES:
        if module_name in _SANDBOXED_ROOT_MODULES:
            continue
        module = _import(module_name)
        original_root = getattr(module, "get_project_root", None)
        if original_root is None:
            raise RuntimeError(
                f"{module_name}.get_project_root is gone; see STATE_ROOT_MODULES"
            )
        module.get_project_root = _relocating_root(original_root)
        _SANDBOXED_ROOT_MODULES.add(module_name)

def _relocating_root(original_root: Any) -> Any:
    repo_root = REPO_ROOT

    def sandboxed_root() -> Path:
        sandbox = _current_sandbox()
        resolved = original_root()
        if sandbox is None:
            return resolved
        try:
            absolute = Path(resolved).resolve()
        except (OSError, RuntimeError):
            return resolved
        if absolute == repo_root or absolute.is_relative_to(repo_root):
            return sandbox.parent
        return resolved

    return sandboxed_root

def activate_state_sandbox(sandbox: Path) -> Path:
    """Point the wrappers at ``sandbox`` for the running test."""
    install_state_sandbox()
    _set_sandbox(sandbox / ".amussis")
    sandbox_dir = _SANDBOX_STATE_DIR
    assert sandbox_dir is not None
    return sandbox_dir

def deactivate_state_sandbox() -> None:
    """Return to the session sandbox after a test.

    Falls back to the session sandbox rather than to ``None``: four test modules
    call ``load_all()`` at module scope, which runs during *collection*, and a
    ``None`` fallback would leave every write between tests unrelocated and
    unguarded again.
    """
    _set_sandbox(_SESSION_STATE_DIR)

def activate_session_sandbox(root: Path) -> Path:
    """Arm a process-wide sandbox for collection and anything between tests.

    Plugin discovery executes code from ``<project root>/.amussis/plugins``,
    and several test modules trigger it at *module scope* -- during collection,
    before any fixture body runs.  With ``AMUSSIS_TRUST_PLUGINS=1`` exported
    (the exact variable the CLI tells operators to set) that executed a plugin
    out of the developer's real plugin directory under ``--collect-only``.
    Arming here, from ``pytest_configure``, closes that window.
    """
    global _SESSION_STATE_DIR
    install_state_sandbox()
    _SESSION_STATE_DIR = root / ".amussis"
    _set_sandbox(_SESSION_STATE_DIR)
    return _SESSION_STATE_DIR

def deactivate_session_sandbox() -> None:
    """Disarm the session sandbox at the end of the pytest run."""
    global _SESSION_STATE_DIR
    _SESSION_STATE_DIR = None
    _set_sandbox(None)

def _describe_caller() -> str:
    """Name the production (or test) frames that issued the write.

    Frames from *this* module are dropped first: the audit hook, the raiser and
    this function all live here, so ``extract_stack()`` otherwise ends at the
    hook and every non-production write reported ``_hermetic_state.py:NNN:
    _audit_hook`` -- a location that tells the reader nothing and is not where
    they wrote the code.
    """
    own_file = __file__.replace("\\", "/")
    frames = [
        frame
        for frame in traceback.extract_stack()
        if frame.filename.replace("\\", "/") != own_file
    ]
    production = [
        frame
        for frame in frames
        if "/amussis/" in frame.filename.replace("\\", "/")
        and "/tests/" not in frame.filename.replace("\\", "/")
    ]
    if production:
        return "\n".join(
            f"  {frame.filename}:{frame.lineno}:{frame.name}"
            for frame in production[-5:]
        )
    test_frames = [
        frame
        for frame in frames
        if "/tests/" in frame.filename.replace("\\", "/")
    ]
    if test_frames:
        frame = test_frames[-1]
        return f"  {frame.filename}:{frame.lineno}:{frame.name} (test code)"
    if frames:
        frame = frames[-1]
        return f"  {frame.filename}:{frame.lineno}:{frame.name}"
    return "  (no frame information available)"

def _state_dirs() -> tuple[Path, ...]:
    """Every directory that must be treated as the developer's real state.

    The checkout's own ``.amussis`` is the anchor, derived from ``__file__``
    so it does not move with the CWD.  Production, however, derives the root
    from ``get_project_root()`` (CWD or ``AMUSSIS_ROOT``), so
    ``cd amussis && pytest tests`` resolves state to
    ``<checkout>/amussis/.amussis`` -- a *different* directory, which the
    static anchor alone would let through unguarded.

    Only roots **inside the checkout** are added.  A test that chooses its own
    root (``tmp_path``, an explicit ``--state``) must stay untouched; widening
    to it would flag every sandboxed write.
    """
    try:
        dynamic_root = paths.get_project_root()
    except (OSError, RuntimeError, ValueError):  # pragma: no cover - resolution must never break the guard
        return (REPO_STATE_DIR,)
    try:
        inside_checkout = Path(dynamic_root).is_relative_to(REPO_ROOT)
    except (OSError, TypeError, ValueError):
        return (REPO_STATE_DIR,)
    if not inside_checkout or Path(dynamic_root) == REPO_ROOT:
        return (REPO_STATE_DIR,)
    link = Path(dynamic_root) / ".amussis"
    try:
        real = link.resolve()
    except (OSError, RuntimeError):
        return (REPO_STATE_DIR, link)
    return tuple(dict.fromkeys((REPO_STATE_DIR, link, real)))


_FD_LINK_ROOTS = ("/proc/self/fd", "/dev/fd")


def _dir_fd_base(dir_fd: Any) -> Path | None:
    """Resolve a ``dir_fd`` to the directory relative operands are joined to.

    ``os.remove("plan.json", dir_fd=<real dir fd>)`` names no state directory in
    its path argument at all, so ignoring the fd let a caller delete the real
    plan through the guard.

    Linux exposes descriptors under ``/proc/self/fd`` and the BSDs (including
    macOS) under ``/dev/fd``; neither exists on Windows, where ``dir_fd`` is
    unsupported anyway.  A ``None`` return means "could not tell", which
    :func:`_guard_target` treats as a failure for relative operands.
    """
    if not isinstance(dir_fd, int) or dir_fd < 0:
        return None
    for root in _FD_LINK_ROOTS:
        try:
            target = Path(os.readlink(f"{root}/{dir_fd}"))
        except (OSError, ValueError):
            continue
        if target.is_absolute():
            return target
    return None


def _guard_int_path(fd: int) -> str | None:
    if fd < 0:
        return None
    resolved_fd = _dir_fd_base(fd)
    if resolved_fd is None:
        return None
    return _guard_target(resolved_fd)


def _unresolvable_dir_fd_target(
    text: str, base: Path | None, dir_fd: Any
) -> str | None:
    if base is not None:
        return None
    if not isinstance(dir_fd, int) or dir_fd < 0:
        return None
    if os.path.isabs(text):
        return None
    return f"<unresolvable dir_fd={dir_fd}> {text}"


def _absolute_guard_path(text: str, base: Path | None) -> Path | None:
    try:
        joined = os.path.join(base, text) if base is not None else text
        return Path(os.path.abspath(joined))
    except (OSError, ValueError):
        return None


def _matches_any_state_dir(path: Path, dirs: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(state_dir) for state_dir in dirs)


def _resolve_guard_path(absolute: Path) -> Path | None:
    try:
        return absolute.resolve()
    except (OSError, RuntimeError):
        return None


def _guard_text_target(text: str, dir_fd: Any) -> str | None:
    base = _dir_fd_base(dir_fd)
    unresolvable = _unresolvable_dir_fd_target(text, base, dir_fd)
    if unresolvable is not None:
        return unresolvable
    absolute = _absolute_guard_path(text, base)
    if absolute is None:
        return None
    state_dirs = _state_dirs()
    if _matches_any_state_dir(absolute, (*state_dirs, REPO_STATE_DIR_LINK)):
        return str(absolute)
    resolved = _resolve_guard_path(absolute)
    if resolved is None:
        return None
    if _matches_any_state_dir(resolved, state_dirs):
        return str(resolved)
    return None


def _guard_target(path: Any, dir_fd: Any = None) -> str | None:
    """Return the real path when *path* names the real state directory.

    Purely path-based: resolve, then compare.  A ``".amussis" in text``
    pre-filter used to gate this and was the one hole in the matcher --
    ``os.chdir(REPO_STATE_DIR)`` followed by ``open("p.txt", "w")`` names no
    ``.amussis`` component, and neither does an alias such as
    ``/tmp/alias-realstate/p.txt``.  Both landed in the real directory.

    The cost is bounded by the callers instead: only operations that can
    *write* reach this (see :func:`_audit_hook`), and reads -- the bulk of the
    ~10⁵ audited operations a suite run performs -- never pay for a
    ``resolve()``.
    """
    if isinstance(path, int):
        return _guard_int_path(path)
    try:
        text = os.fsdecode(path)
    except (TypeError, ValueError):
        return None
    return _guard_text_target(text, dir_fd)

class StateWriteViolation(BaseException):
    """A test tried to write the developer's real ``.amussis/``.

    Deliberately **not** a :class:`RuntimeError`.  Production code wraps its
    best-effort bookkeeping in ``except Exception`` -- ``maybe_append_entered_planning``
    and ``maybe_append_execution_drain`` both do -- so a ``RuntimeError`` guard
    would be logged as "Failed to append ..." and the call would *return
    normally*, reporting a prevented violation as success.  A ``BaseException``
    subclass passes through ``except Exception`` untouched, which is the
    semantics a "this must never happen" guard needs.

    The project has hit this class of bug before: ``GrammarUnavailable`` was a
    ``RuntimeError`` swallowed by ``PARSE_INIT_ERRORS``, turning a hard failure
    into a silent "no grammar".
    """


def _raise_guard_violation(operation: str, target: str) -> None:
    raise StateWriteViolation(
        f"{_CURRENT_TEST} writes real user state during the test suite: "
        f"{operation} {target}\n"
        "The suite must leave the checkout's .amussis/ untouched -- an "
        "earlier run destroyed a developer's plan this way.\n"
        "Fix: resolve the path through the sandboxed resolvers in "
        "amussis/tests/_hermetic_state.py (or use set_project_root / "
        "tmp_path), do not write to the real directory.\n"
        "Writer:\n" + _describe_caller()
    )

def _check(operation: str, path: Any, dir_fd: Any = None) -> None:
    target = _guard_target(path, dir_fd)
    if target is not None:
        _raise_guard_violation(operation, target)


def _optional_arg(args: tuple[Any, ...], index: int) -> Any:
    return args[index] if len(args) > index else None


def _open_is_write(mode: Any, flags: Any) -> bool:
    if isinstance(mode, str) and any(c in mode for c in "wax+"):
        return True
    return isinstance(flags, int) and bool(flags & _WRITE_FLAGS)


def _audit_open(event: str, args: tuple[Any, ...]) -> None:
    _ = event
    path, mode, flags = args[0], args[1], args[2]
    if _open_is_write(mode, flags):
        _check("write", path)


def _audit_check_pair(event: str, args: tuple[Any, ...]) -> None:
    _check(event, args[0], _optional_arg(args, 2))
    _check(event, args[1], _optional_arg(args, 3))


def _audit_symlink(event: str, args: tuple[Any, ...]) -> None:
    _check(event, args[1], _optional_arg(args, 2))


def _audit_mkdir(event: str, args: tuple[Any, ...]) -> None:
    _check(event, args[0], _optional_arg(args, 2))


def _audit_remove(event: str, args: tuple[Any, ...]) -> None:
    _check(event, args[0], _optional_arg(args, 1))


def _audit_truncate(event: str, args: tuple[Any, ...]) -> None:
    _check(event, args[0])


def _audit_spawn(event: str, args: tuple[Any, ...]) -> None:
    _check_spawned_child(args, via=event)


_AUDIT_HANDLERS: dict[str, Any] = {
    "open": _audit_open,
    "os.rename": _audit_check_pair,
    "os.replace": _audit_check_pair,
    "os.link": _audit_check_pair,
    "os.symlink": _audit_symlink,
    "os.mkdir": _audit_mkdir,
    "os.rmdir": _audit_remove,
    "os.remove": _audit_remove,
    "os.unlink": _audit_remove,
    "os.truncate": _audit_truncate,
    "subprocess.Popen": _audit_spawn,
    "os.posix_spawn": _audit_spawn,
}


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _GUARD_ACTIVE:
        return
    handler = _AUDIT_HANDLERS.get(event)
    if handler is None:
        return
    handler(event, args)


def _child_working_dir(cwd: Any) -> Path | None:
    """Resolve a spawn ``cwd`` to an absolute path, or ``None`` if unknown."""
    if cwd is None:
        try:
            return Path.cwd().resolve()
        except (OSError, RuntimeError):
            return None
    try:
        text = os.fsdecode(cwd)
    except (TypeError, ValueError):
        return None
    if not text:
        try:
            return Path.cwd().resolve()
        except (OSError, RuntimeError):
            return None
    try:
        return Path(os.path.abspath(text))
    except (OSError, ValueError):
        return None


def _decode_optional_text(value: Any) -> str:
    try:
        return os.fsdecode(value) if value is not None else ""
    except (TypeError, ValueError):
        return ""


def _decode_argv_text(argv: Any) -> str:
    if argv is None:
        return ""
    try:
        if isinstance(argv, (str, bytes, bytearray, os.PathLike)):
            return os.fsdecode(argv)
        return " ".join(
            os.fsdecode(part) if not isinstance(part, str) else part
            for part in argv
        )
    except (TypeError, ValueError):
        return ""


def _derive_exe_from_argv(argv_text: str) -> str:
    first_token = argv_text.lstrip()
    if first_token.startswith('"'):
        closing = first_token.find('"', 1)
        return first_token[1:closing] if closing > 0 else first_token[1:]
    if not first_token:
        return ""
    return first_token.split(None, 1)[0]


def _exe_base_name(exe_text: str) -> str:
    if not exe_text:
        return ""
    return Path(exe_text.replace("\\", "/")).name.lower()


def _is_checked_python_child(exe_text: str, argv_text: str) -> bool:
    exe_base = _exe_base_name(exe_text)
    if not (exe_base.startswith("python") or "python" in exe_base):
        return False
    argv_parts = argv_text.split()
    if "-m amussis" in argv_text or "amussis" in argv_parts[:3]:
        return True
    return "-c" in argv_parts


def _explicit_env_map(env: Any) -> dict[str, str]:
    env_map: dict[str, str] = {}
    try:
        if isinstance(env, dict):
            return {str(k): str(v) for k, v in env.items() if v is not None}
        for entry in env:
            text = (
                entry.decode("utf-8", "surrogateescape")
                if isinstance(entry, (bytes, bytearray))
                else str(entry)
            )
            if "=" in text:
                key, _, value = text.partition("=")
                env_map[key] = value
    except (TypeError, ValueError):
        return {}
    return env_map


def _effective_env_map(env: Any) -> tuple[dict[str, str], bool]:
    if env is None:
        return dict(os.environ), False
    return _explicit_env_map(env), True


def _spawn_roots(cwd: Any, env_map: dict[str, str]) -> list[Path]:
    amussis_root = env_map.get("AMUSSIS_ROOT", "")
    if amussis_root:
        try:
            return [Path(os.path.abspath(amussis_root))]
        except (OSError, ValueError):
            return []
    child_cwd = _child_working_dir(cwd)
    if child_cwd is not None:
        return [child_cwd]
    return []


def _resolved_in_checkout(root: Path) -> Path | None:
    try:
        resolved = root.resolve()
    except (OSError, RuntimeError):
        resolved = root
    if resolved == REPO_ROOT or resolved.is_relative_to(REPO_ROOT):
        return resolved
    return None


def _unsafe_spawn_reason(resolved: Path, explicit_env: bool) -> str:
    if explicit_env:
        how = f"without {SANDBOX_ENV_MARKER} in its explicit environment"
    else:
        how = "inherited env=None (implicit inheritance is not attestation)"
    return (
        f"spawned Python child rooted in the checkout ({resolved}) "
        f"{how}; the child has no write guard of its own and would "
        "resolve state against the developer's real .amussis/. "
        "Pass env={**os.environ, **child_sandbox_env()} or root "
        "the child in a tmp_path."
    )


def _spawned_child_is_unsafe(
    executable: Any, argv: Any, cwd: Any, env: Any
) -> str | None:
    """Return why a spawned child would escape the sandbox, or ``None``.

    Only Python interpreters are in scope: a fresh interpreter is the one
    child that re-derives real state paths from its working directory /
    ``AMUSSIS_ROOT`` with no audit hook of its own.  ``git``/``cargo``/shells
    cannot resolve ``.amussis`` state by themselves, so flagging them would
    criminalise every legitimate tool probe in the suite.

    A child is in scope when it is a Python interpreter launching amussis
    code (``-m amussis``) or an arbitrary ``-c`` probe, and its effective
    root -- ``cwd``, or ``AMUSSIS_ROOT`` when the child environment sets it --
    resolves inside this checkout.  An in-scope child is safe only when it
    carries an *explicit* sandbox marker: the caller passed ``env=...``
    containing ``AMUSSIS_TEST_SANDBOX_DIR``.  ``env=None`` inherits
    ``os.environ`` implicitly; inheritance is never treated as attestation,
    because the marker exported by ``pytest_configure`` would make every
    inherited child look marked while proving nothing about the child --
    this check would be structurally dead.  A ``tmp_path``-rooted child (the
    ``followup_scan`` shape) passes on the root test alone, marker or not.
    Non-amussis interpreter launches (``python -m mypy``/``pyflakes``/
    ``bandit`` and friends) are tool probes, not state writers: they are out
    of scope even in-tree, exactly like ``git``/``cargo``.
    """
    exe_text = _decode_optional_text(executable)
    argv_text = _decode_argv_text(argv)
    if not exe_text:
        # Windows passes ``executable=None`` for list-form spawns (only
        # POSIX fills it from ``args[0]``); the program name then lives
        # only in the command-line string. Derive it from the first
        # token, which ``list2cmdline`` quotes when it carries spaces.
        exe_text = _derive_exe_from_argv(argv_text)
    if not _is_checked_python_child(exe_text, argv_text):
        # ``python -m amussis`` via a shell still ends in a Python child
        # whose own spawn event will be checked; ``python -m mypy`` /
        # ``pyflakes`` / ``bandit`` and friends never resolve amussis
        # state and stay out of scope even in-tree.
        return None
    # Implicit inheritance reads the effective values (for root detection)
    # but never lets the inherited marker attest safety.
    env_map, explicit_env = _effective_env_map(env)
    if explicit_env and SANDBOX_ENV_MARKER in env_map:
        return None
    # Effective root: production derives state from ``AMUSSIS_ROOT`` when it
    # is set, else from the working directory.  Judge that one root, not
    # both -- a child explicitly rooted at a tmp project from an in-tree cwd
    # (the hash-seed determinism probes) is the canonical safe shape, while
    # an in-tree ``AMUSSIS_ROOT`` under a tmp cwd is the escape.  Checking
    # ``cwd`` unconditionally would flag the first and miss nothing the
    # second needs.
    for root in _spawn_roots(cwd, env_map):
        resolved = _resolved_in_checkout(root)
        if resolved is not None:
            return _unsafe_spawn_reason(resolved, explicit_env)
    return None


def _spawn_arguments(
    args: tuple[Any, ...], via_is_popen: bool
) -> tuple[Any, Any, Any, Any]:
    executable = _optional_arg(args, 0)
    argv = _optional_arg(args, 1)
    if via_is_popen:
        return executable, argv, _optional_arg(args, 2), _optional_arg(args, 3)
    return executable, argv, None, _optional_arg(args, 2)


def _check_spawned_child(args: tuple[Any, ...], *, via: str) -> None:
    """Fail the test when a spawned interpreter would escape the sandbox."""
    executable, argv, cwd, env = _spawn_arguments(
        args, via == "subprocess.Popen"
    )
    reason = _spawned_child_is_unsafe(executable, argv, cwd, env)
    if reason is not None:
        _raise_guard_violation(via, reason)


def child_sandbox_env() -> dict[str, str]:
    """Environment fragment marking subprocess children as sandboxed.

    ``pytest_configure`` exports this into ``os.environ`` so every child this
    process spawns *by inheritance* carries the marker; tests that build an
    explicit child ``env`` from ``os.environ`` keep it for free.  The value is
    the session sandbox (or the active per-test sandbox) so a child that does
    install the guard cooperates with the same tree.
    """
    sandbox = _current_sandbox()
    if sandbox is None and _SESSION_STATE_DIR is not None:
        sandbox = _SESSION_STATE_DIR
    return {SANDBOX_ENV_MARKER: str(sandbox) if sandbox is not None else "1"}

_ORIGINAL_OS_OPEN: Any = None

def _install_os_open_guard() -> None:
    """Make ``os.open`` carry the ``dir_fd`` its audit event drops.

    The ``open`` audit event carries ``(path, mode, flags)`` but never
    ``dir_fd``, so a write through a descriptor of the real state directory
    looked like an ordinary relative path.  Patching ``os.open`` in place
    keeps every ``os.open(...)`` caller on the guarded implementation while
    the closure over ``original`` makes double installation impossible.  The
    wrapper only checks writes: reads stay untouched, matching the write-only
    guard contract.
    """
    global _ORIGINAL_OS_OPEN
    if _ORIGINAL_OS_OPEN is not None:
        return
    original = os.open
    _ORIGINAL_OS_OPEN = original

    @functools.wraps(original)
    def guarded_open(
        path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if _GUARD_ACTIVE and dir_fd is not None and flags & _WRITE_FLAGS:
            _check("open", path, dir_fd)
        if dir_fd is None:
            return original(path, flags, mode)
        return original(path, flags, mode, dir_fd=dir_fd)

    os.open = guarded_open

def install_state_write_guard() -> None:
    """Fail the running test on any write into the real ``.amussis/``.

    ``sys.addaudithook`` cannot be removed, so the hook is installed once per
    process and switched on by the fixture.
    """
    global _GUARD_INSTALLED
    if not _GUARD_INSTALLED:
        sys.addaudithook(_audit_hook)
        _install_os_open_guard()
        _GUARD_INSTALLED = True

def set_guard_active(active: bool, *, test_id: str | None = None) -> None:
    """Enable or disable the write guard for the current test."""
    global _GUARD_ACTIVE, _CURRENT_TEST
    if test_id is not None:
        _CURRENT_TEST = test_id
    _GUARD_ACTIVE = active

__all__ = [
    "REPO_ROOT",
    "REPO_STATE_DIR",
    "SANDBOX_ENV_MARKER",
    "STATE_PATH_RESOLVERS",
    "STATE_ROOT_MODULES",
    "StateWriteViolation",
    "child_sandbox_env",
    "activate_session_sandbox",
    "activate_state_sandbox",
    "deactivate_session_sandbox",
    "deactivate_state_sandbox",
    "install_state_sandbox",
    "install_state_write_guard",
    "set_guard_active",
]
