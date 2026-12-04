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

_SANDBOX_STATE_DIR: Path | None = None

_SESSION_STATE_DIR: Path | None = None

_GUARD_INSTALLED = False
_GUARD_ACTIVE = False
_CURRENT_TEST = "<collection>"

_SANDBOXED_RESOLVERS: set[tuple[str, str]] = set()
_SANDBOXED_ROOT_MODULES: set[str] = set()

def _relocating(original: Any) -> Any:
    """Wrap a state-path resolver so this checkout's result moves to the sandbox.

    A result outside the real state directories -- an explicit ``--state`` path,
    a test's own override, a ``tmp_path`` project root -- is returned untouched,
    which keeps ``set_project_root`` tests resolving inside their own root.  The
    sandbox is read per call, so one wrapper serves every test in the process.
    """

    def relocated(*args: Any, **kwargs: Any) -> Any:
        resolved = original(*args, **kwargs)
        sandbox = _SANDBOX_STATE_DIR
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
        sandbox = _SANDBOX_STATE_DIR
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
    global _SANDBOX_STATE_DIR
    install_state_sandbox()
    _SANDBOX_STATE_DIR = sandbox / ".amussis"
    return _SANDBOX_STATE_DIR

def deactivate_state_sandbox() -> None:
    """Return to the session sandbox after a test.

    Falls back to the session sandbox rather than to ``None``: four test modules
    call ``load_all()`` at module scope, which runs during *collection*, and a
    ``None`` fallback would leave every write between tests unrelocated and
    unguarded again.
    """
    global _SANDBOX_STATE_DIR
    _SANDBOX_STATE_DIR = _SESSION_STATE_DIR

def activate_session_sandbox(root: Path) -> Path:
    """Arm a process-wide sandbox for collection and anything between tests.

    Plugin discovery executes code from ``<project root>/.amussis/plugins``,
    and several test modules trigger it at *module scope* -- during collection,
    before any fixture body runs.  With ``AMUSSIS_TRUST_PLUGINS=1`` exported
    (the exact variable the CLI tells operators to set) that executed a plugin
    out of the developer's real plugin directory under ``--collect-only``.
    Arming here, from ``pytest_configure``, closes that window.
    """
    global _SESSION_STATE_DIR, _SANDBOX_STATE_DIR
    install_state_sandbox()
    _SESSION_STATE_DIR = root / ".amussis"
    _SANDBOX_STATE_DIR = _SESSION_STATE_DIR
    return _SESSION_STATE_DIR

def deactivate_session_sandbox() -> None:
    """Disarm the session sandbox at the end of the pytest run."""
    global _SESSION_STATE_DIR, _SANDBOX_STATE_DIR
    _SESSION_STATE_DIR = None
    _SANDBOX_STATE_DIR = None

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
    except Exception:  # pragma: no cover - resolution must never break the guard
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
        return None
    try:
        text = os.fsdecode(path)
    except (TypeError, ValueError):
        return None
    base = _dir_fd_base(dir_fd)
    if base is None and isinstance(dir_fd, int) and dir_fd >= 0:
        if not os.path.isabs(text):
            return f"<unresolvable dir_fd={dir_fd}> {text}"
    try:
        absolute = (
            Path(os.path.abspath(os.path.join(base, text)))
            if base is not None
            else Path(os.path.abspath(text))
        )
    except (OSError, ValueError):
        return None
    state_dirs = _state_dirs()
    if any(
        absolute.is_relative_to(state_dir)
        for state_dir in (*state_dirs, REPO_STATE_DIR_LINK)
    ):
        return str(absolute)
    try:
        resolved = absolute.resolve()
    except (OSError, RuntimeError):
        return None
    if any(resolved.is_relative_to(state_dir) for state_dir in state_dirs):
        return str(resolved)
    return None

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


def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _GUARD_ACTIVE:
        return
    if event == "open":
        path, mode, flags = args[0], args[1], args[2]
        writing = isinstance(mode, str) and any(c in mode for c in "wax+")
        if not writing and isinstance(flags, int):
            writing = bool(flags & _WRITE_FLAGS)
        if not writing:
            return
        _check("write", path)
        return
    if event in {"os.rename", "os.replace"}:
        _check(event, args[0], args[2] if len(args) > 2 else None)
        _check(event, args[1], args[3] if len(args) > 3 else None)
        return
    if event == "os.link":
        _check(event, args[1], args[3] if len(args) > 3 else None)
        return
    if event == "os.symlink":
        _check(event, args[1], args[2] if len(args) > 2 else None)
        return
    if event == "os.mkdir":
        _check(event, args[0], args[2] if len(args) > 2 else None)
        return
    if event in {"os.rmdir", "os.remove", "os.unlink"}:
        _check(event, args[0], args[1] if len(args) > 1 else None)
        return
    if event == "os.truncate":
        _check(event, args[0])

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
    "STATE_PATH_RESOLVERS",
    "STATE_ROOT_MODULES",
    "StateWriteViolation",
    "activate_session_sandbox",
    "activate_state_sandbox",
    "deactivate_session_sandbox",
    "deactivate_state_sandbox",
    "install_state_sandbox",
    "install_state_write_guard",
    "set_guard_active",
]
