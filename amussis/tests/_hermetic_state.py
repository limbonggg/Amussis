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

#: The checkout that owns this file.
REPO_ROOT = Path(__file__).resolve().parents[2]

#: The checkout's state directory, with *every* component resolved.
#:
#: ``.resolve()`` on the final component is load-bearing: ``.amussis`` may
#: itself be a symlink to another location, and an unresolved constant makes
#: every ``is_relative_to`` comparison fail -- silently disabling both the
#: resolver redirect and the write guard at once, while writes still land in
#: the real target.  Non-strict, so a checkout without the directory is fine.
REPO_STATE_DIR = (REPO_ROOT / ".amussis").resolve()

#: The unresolved spelling, kept only as a cheap lexical fast path in the guard.
REPO_STATE_DIR_LINK = REPO_ROOT / ".amussis"

#: Path resolvers that return a path inside the state directory.
#:
#: Each entry is ``(module, attribute)``; the attribute is a callable returning
#: a :class:`~pathlib.Path` (or ``None``).  Rebinding by identity covers every
#: module that did ``from ... import <attribute>``.
#:
#: ``amussis/tests/test_hermetic_state.py`` keeps this list honest: it fails
#: when production grows a new ``.amussis`` path construction that is
#: neither listed here nor exempted there.
STATE_PATH_RESOLVERS: tuple[tuple[str, str], ...] = (
    # plan.json, progression.jsonl, state*.json
    ("amussis.engine._state.schema", "get_state_dir"),
    # query.json (the saved review/scan payload)
    ("amussis.base.search.query_paths", "query_file_path"),
    # config.json -- ``load_config`` also *migrates* legacy ``state-*.json``
    # files into it on first run, so this is a write path, not just a read.
    ("amussis.base.config", "_default_config_file"),
    # project_policy.json (triage/review rules)
    ("amussis.engine._plan.policy.project", "_default_policy_path"),
    # review_packets/, review_packet_blind*.json, subagents/runs, external sessions
    ("amussis.intelligence.review.runtime.paths", "review_packet_dir"),
    ("amussis.intelligence.review.runtime.paths", "blind_packet_path"),
    ("amussis.intelligence.review.runtime.paths", "subagent_runs_dir"),
    ("amussis.intelligence.review.runtime.paths", "external_session_root"),
)

#: Modules whose ``get_project_root`` use is *only* state-directory
#: construction, and which therefore need the root itself sandboxed.
#:
#: ``helpers/state.py`` scans the directory (``glob("state-*.json")``) before it
#: returns a path, so relocating the result would leave the scan -- and the
#: developer's real state file it can find -- in place.  ``by_language.py``
#: builds ``state-<lang>.json`` the same way.
STATE_ROOT_MODULES: tuple[str, ...] = (
    "amussis.app.commands.helpers.state",
    "amussis.app.commands.helpers.by_language",
    # Discovers ``<root>/.amussis/plugins/*.py`` and, when the operator
    # trusts plugins, *executes* them.  A test run must never import code out of
    # the developer's real plugin directory.
    "amussis.languages._framework.registry.discovery",
)

_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

#: Sandbox state directory for the test currently running, else ``None``.
#:
#: Module-level rather than a ``ContextVar``: the wrappers are bound once per
#: process (see :func:`_rebind_everywhere`), so they must read the sandbox at
#: *call* time, and audit hooks also fire on worker threads that tests start.
_SANDBOX_STATE_DIR: Path | None = None

#: Process-wide sandbox for collection and the gaps between tests.
#:
#: Collection runs before any fixture body, so ``_SANDBOX_STATE_DIR`` has to be
#: pre-armed rather than starting at ``None``; see
#: :func:`activate_session_sandbox`.
_SESSION_STATE_DIR: Path | None = None

_GUARD_INSTALLED = False
_GUARD_ACTIVE = False
_CURRENT_TEST = "<collection>"

#: What :func:`install_state_sandbox` has already rebound, so it is idempotent
#: without marking the wrapper functions themselves.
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

    # ``wraps`` keeps ``__name__``/``__doc__``/``__wrapped__``, so a test that
    # introspects a resolver (``inspect.signature``, a docstring) still sees the
    # real function rather than ``(*args, **kwargs)``.
    return functools.wraps(original)(relocated)

def _rebind_everywhere(original: Any, replacement: Any) -> int:
    """Rebind every module attribute that holds *original*, under any name.

    ``from x import f`` copies the reference, and so does
    ``from x import f as _f``.  Keying on the attribute *name* only catches the
    first form: ``review/batch/orchestrator.py`` and ``review/external.py``
    import the review-path resolvers as ``_blind_packet_path`` /
    ``_review_packet_dir`` / ``_external_session_root`` and kept calling the
    real functions.  Matching on identity alone covers every alias.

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
    # ``REPO_ROOT``, not ``REPO_STATE_DIR.parent``: with a symlinked
    # ``.amussis`` the resolved state dir lives somewhere else entirely.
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
        # Same tight criterion as :func:`_state_dirs`: any root *inside* the
        # checkout is the developer's tree, so its state directory must not be
        # read from or written to.  A test's own root stays untouched.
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
    # Compare on forward slashes: ``co_filename`` is ``C:\...\amussis\...``
    # on Windows, where a literal "/amussis/" test matches nothing and every
    # violation would fall through to the bare fallback frame.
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
    # No production frame means the write was issued from test code directly.
    # Name it anyway: "the writer is test code" sends the reader bisecting.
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
    # ``get_project_root`` already resolves on every branch (``paths.py``), so
    # this is not a second ``resolve()`` on the hot path.
    try:
        inside_checkout = Path(dynamic_root).is_relative_to(REPO_ROOT)
    except (OSError, TypeError, ValueError):
        return (REPO_STATE_DIR,)
    if not inside_checkout or Path(dynamic_root) == REPO_ROOT:
        return (REPO_STATE_DIR,)
    link = Path(dynamic_root) / ".amussis"
    # Resolve the final component too: ``<cwd>/.amussis`` can itself be a
    # symlink, which is exactly the hole ``REPO_STATE_DIR`` was fixed for.  An
    # unresolved dynamic anchor would re-open it at the cwd-derived root.
    try:
        real = link.resolve()
    except (OSError, RuntimeError):
        # Fail closed: an anchor we cannot resolve is still an anchor we must
        # guard, so keep the lexical path rather than dropping it.
        return (REPO_STATE_DIR, link)
    # Keep both spellings.  A caller may hand back a path written *through* the
    # link (``<cwd>/.amussis/plan.json``); comparing only against the target
    # would miss it when the link dangles, exactly the asymmetry
    # ``REPO_STATE_DIR``/``REPO_STATE_DIR_LINK`` exists to avoid.
    return tuple(dict.fromkeys((REPO_STATE_DIR, link, real)))


#: Where the kernel exposes an open descriptor as a path, by platform.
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
        # macOS's ``/dev/fd/N`` readlinks to the bare fd ("3"), not a path.
        # A relative result would silently become ``cwd/3/...``, so treat it as
        # unresolvable and let the fail-closed branch handle relative operands.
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
        # A relative operand with an unresolvable fd cannot be proven safe.
        # Failing closed is the only honest option: silently allowing it is the
        # hole this branch exists to close.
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
    # Lexical fast path: no syscalls past ``getcwd``, and it settles both the
    # direct spelling and the through-the-symlink spelling.
    if any(
        absolute.is_relative_to(state_dir)
        for state_dir in (*state_dirs, REPO_STATE_DIR_LINK)
    ):
        return str(absolute)
    # Anything else can still reach the directory through a symlinked ancestor
    # or through a relative name after a ``chdir``, so resolve before deciding.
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
            # A read cannot corrupt state, so it never pays for a resolve().
            return
        _check("write", path)
        return
    if event in {"os.rename", "os.replace"}:
        # Both directions are destructive: writing ``dst`` clobbers a real
        # artifact, and moving ``src`` out of the directory destroys it just as
        # effectively (``Path.rename`` raises this event with args=(src, dst)).
        # Each side has its own fd: (src, dst, src_dir_fd, dst_dir_fd).
        _check(event, args[0], args[2] if len(args) > 2 else None)
        _check(event, args[1], args[3] if len(args) > 3 else None)
        return
    if event == "os.link":
        # (src, dst, src_dir_fd, dst_dir_fd); ``dst`` is the new entry.
        _check(event, args[1], args[3] if len(args) > 3 else None)
        return
    if event == "os.symlink":
        # (src, dst, dir_fd); ``dst`` is the new entry.
        _check(event, args[1], args[2] if len(args) > 2 else None)
        return
    if event == "os.mkdir":
        # (path, mode, dir_fd)
        _check(event, args[0], args[2] if len(args) > 2 else None)
        return
    if event in {"os.rmdir", "os.remove", "os.unlink"}:
        # (path, dir_fd)
        _check(event, args[0], args[1] if len(args) > 1 else None)
        return
    if event == "os.truncate":
        # (path, length) -- the second argument is a size, not a dir_fd.
        _check(event, args[0])

def install_state_write_guard() -> None:
    """Fail the running test on any write into the real ``.amussis/``.

    ``sys.addaudithook`` cannot be removed, so the hook is installed once per
    process and switched on by the fixture.
    """
    global _GUARD_INSTALLED
    if not _GUARD_INSTALLED:
        sys.addaudithook(_audit_hook)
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
