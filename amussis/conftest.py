"""Shared pytest fixtures for amussis test suite."""

from __future__ import annotations

import logging
import os
import shutil
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, cast

import pytest

from amussis.base.config.trust import reset_runtime_trust
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.base.discovery.source import clear_source_file_cache_for_tests
# ``amussis.tests`` is excluded from the built distribution, but this root
# conftest is shipped in it. Keep the hermetic state machinery when the
# helper is importable (every in-repo run) and fall back to the env/operator
# isolation alone when it is not (pytest collection against an installed
# wheel) rather than failing collection with ModuleNotFoundError. A missing
# *helper* inside a present ``amussis.tests`` still raises: that is a broken
# checkout, not an installed wheel.
class _HermeticStateModule(Protocol):
    """Subset of the test-only hermetic state module used by this conftest."""

    def activate_session_sandbox(self, root: Path) -> Path: ...
    def activate_state_sandbox(self, sandbox: Path) -> Path: ...
    def deactivate_session_sandbox(self) -> None: ...
    def deactivate_state_sandbox(self) -> None: ...
    def install_state_write_guard(self) -> None: ...
    def set_guard_active(
        self, active: bool, *, test_id: str | None = None
    ) -> None: ...
    def child_sandbox_env(self) -> dict[str, str]: ...

    SANDBOX_ENV_MARKER: str


_hermetic_state: _HermeticStateModule | None = None
try:
    from amussis.tests import _hermetic_state as _hermetic_state_module
except ModuleNotFoundError as exc:
    if exc.name != "amussis.tests":
        raise
else:
    _hermetic_state = cast(_HermeticStateModule, _hermetic_state_module)

# Every ``AMUSSIS_*`` variable production code reads, enumerated from the
# package itself.  Test-only overrides such as ``AMUSSIS_TEST_*`` are
# excluded; operator exports (``AMUSSIS_NO_BADGE`` was the observed repro)
# must not change test outcomes.  Both pytest_configure and the autouse
# fixture consume this one list, so collection-time imports and test bodies
# stay hermetic.
_HOSTILE_ENV = (
    "AMUSSIS_AGENT",
    "AMUSSIS_BADGE_PATH",
    "AMUSSIS_COMPACT_STATE",
    "AMUSSIS_CSHARP_ROSLYN_CMD",
    "AMUSSIS_CSHARP_ROSLYN_MAX_EDGES",
    "AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES",
    "AMUSSIS_CSHARP_ROSLYN_TIMEOUT_SECONDS",
    "AMUSSIS_DUPES_DEBUG",
    "AMUSSIS_DUPES_DEBUG_EVERY",
    "AMUSSIS_JSCPD_TIMEOUT_SECONDS",
    "AMUSSIS_LOG_LEVEL",
    "AMUSSIS_NO_BADGE",
    "AMUSSIS_OPERATOR_CONFIG",
    "AMUSSIS_REVIEW_ANCHOR_KEY",
    "AMUSSIS_PMD_THREADS",
    "AMUSSIS_ROOT",
    "AMUSSIS_RUST_TOOL_TIMEOUT",
    "AMUSSIS_SCAN_TIMEOUT_SECONDS",
    "AMUSSIS_SCAN_WORKERS",
    "AMUSSIS_STATE_BACKEND",
    "AMUSSIS_ALLOW_TOOL_EXECUTION",
    "AMUSSIS_UNTRUSTED_PROJECT",
    "AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS",
    "RUSTDOCFLAGS",
    "AMUSSIS_SRC",
    "AMUSSIS_TRUST_PLUGINS",
    "AMUSSIS_WORKFLOW_MODE",
)

_USER_ENVIRONMENT_KEYS = (
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
    "TREE_SITTER_LANGUAGE_PACK_CACHE_DIR",
    "RUSTUP_HOME",
)

_CONFIGURE_ENV_KEYS = tuple(
    dict.fromkeys(
        (*_HOSTILE_ENV, "AMUSSIS_OPERATOR_CONFIG", *_USER_ENVIRONMENT_KEYS)
    )
)


logger = logging.getLogger(__name__)


def _is_directory(path: Path) -> bool:
    """Return whether *path* is a directory; unreadable paths count as absent."""
    try:
        return path.is_dir()
    except OSError as exc:
        logger.debug("skipping unreadable rustup path %s: %s", path, exc)
        return False


def _discover_rustup_home(env: Mapping[str, str]) -> Path | None:
    """Return the developer's real rustup home from an unsandboxed *env*."""
    explicit = env.get("RUSTUP_HOME")
    if explicit:
        candidate = Path(explicit)
        return candidate if _is_directory(candidate) else None
    home_vars = (
        ("USERPROFILE", "HOME") if os.name == "nt" else ("HOME", "USERPROFILE")
    )
    for name in home_vars:
        value = env.get(name)
        if not value:
            continue
        candidate = Path(value) / ".rustup"
        if _is_directory(candidate):
            return candidate
    return None


def _windows_directory_junction(target: Path, link: Path) -> bool:
    """Create a privilege-free directory junction on Windows, if possible."""
    if os.name != "nt":
        return False
    try:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    except (ImportError, OSError, AttributeError, NotImplementedError):
        return False
    return True


_REPARSE_POINT_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link_or_junction(path: Path) -> bool:
    """True for a symlink or a Windows reparse point (e.g. directory junction)."""
    try:
        if os.path.islink(path):
            return True
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT_FLAG)


def _unlink_entry(path: Path) -> None:
    """Remove a link, junction or file without descending into its target."""
    last_error: OSError | None = None
    for remove in (os.unlink, os.rmdir):
        try:
            remove(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            last_error = exc
    logger.debug("could not remove sandbox link %s: %s", path, last_error)


def _remove_sandbox_tree(root: Path) -> None:
    """Delete *root* without following symlinks or Windows junctions.

    ``shutil.rmtree`` refuses symlinks, but on Windows a directory junction
    reports ``is_dir(follow_symlinks=False)`` as true and ``islink()`` as
    false, so it recurses through the junction and deletes the real toolchain
    it points at.  Every link or reparse point is removed as an entry before
    its target can be visited.
    """
    if not os.path.lexists(root):
        return
    if _is_link_or_junction(root):
        _unlink_entry(root)
        return
    pending: list[tuple[Path, bool]] = [(root, False)]
    while pending:
        path, expanded = pending.pop()
        if not expanded:
            if _is_link_or_junction(path):
                _unlink_entry(path)
                continue
            try:
                is_directory = path.is_dir()
            except OSError as exc:
                logger.debug("skipping unreadable sandbox path %s: %s", path, exc)
                continue
            if not is_directory:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.debug(
                        "could not remove sandbox file %s: %s", path, exc
                    )
                continue
            pending.append((path, True))
            try:
                entries = list(path.iterdir())
            except OSError as exc:
                logger.debug(
                    "could not list sandbox directory %s: %s", path, exc
                )
                continue
            pending.extend((entry, False) for entry in entries)
            continue
        try:
            path.rmdir()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.debug("could not remove sandbox directory %s: %s", path, exc)


def _link_toolchain_entry(link: Path, target: Path) -> None:
    """Expose *target* at *link*, degrading when the host forbids links.

    Windows without Developer Mode raises ``OSError`` (or
    ``NotImplementedError``) for ``symlink_to``; a directory junction works
    without that privilege.  If neither is available, or the entry cannot be
    inspected, it is skipped instead of aborting pytest collection: the
    sandboxed ``RUSTUP_HOME`` still exists and no exported path points at the
    real tree.
    """
    try:
        is_directory = target.is_dir()
    except OSError as exc:
        logger.debug("skipping unreadable rustup toolchain %s: %s", target, exc)
        return
    try:
        link.symlink_to(target, target_is_directory=is_directory)
        return
    except (OSError, NotImplementedError):
        pass
    if is_directory:
        _windows_directory_junction(target, link)


def _sandbox_rustup_home(home: Path, real_rustup_home: Path | None) -> Path:
    """Create a sandbox ``RUSTUP_HOME`` that discovers real toolchains.

    Rustup proxies resolve installed toolchains through ``RUSTUP_HOME``.
    Exporting the developer's real directory there would let a test carrying a
    ``rust-toolchain.toml`` write into the developer's rustup state.  Instead
    only the installed ``toolchains/*`` directories are linked into the
    sandbox (symlinks, or directory junctions when symlinks are unavailable),
    and ``settings.toml`` is copied so settings writes and new installs or
    toolchain switches land in the sandbox.  The links redirect discovery; they
    are not a read-only barrier, so tests must not mutate files inside an
    installed toolchain.  No exported path names the real tree.
    """
    rustup_home = home / ".rustup"
    rustup_home.mkdir(parents=True, exist_ok=True)
    if real_rustup_home is None or not _is_directory(real_rustup_home):
        return rustup_home
    real_toolchains = real_rustup_home / "toolchains"
    if _is_directory(real_toolchains):
        sandbox_toolchains = rustup_home / "toolchains"
        sandbox_toolchains.mkdir(exist_ok=True)
        try:
            toolchains = sorted(real_toolchains.iterdir())
        except OSError as exc:
            logger.debug(
                "skipping unreadable rustup toolchains directory %s: %s",
                real_toolchains,
                exc,
            )
            toolchains = []
        for toolchain in toolchains:
            link = sandbox_toolchains / toolchain.name
            try:
                if link.exists() or link.is_symlink():
                    continue
                _link_toolchain_entry(link, toolchain.resolve())
            except OSError as exc:
                logger.debug(
                    "skipping unreadable rustup toolchain %s: %s", toolchain, exc
                )
    settings = real_rustup_home / "settings.toml"
    try:
        if settings.is_file():
            shutil.copyfile(settings, rustup_home / "settings.toml")
    except OSError as exc:
        logger.debug("skipping unreadable rustup settings %s: %s", settings, exc)
    return rustup_home


def _sandbox_user_environment(
    home: Path, real_rustup_home: Path | None
) -> dict[str, str]:
    """Create the sandbox user tree under *home* and return its env vars.

    Shared by ``pytest_configure`` (collection/session sandbox, armed before
    test modules import) and ``isolated_user_environment`` (per-test tree), so
    both stages redirect the same platform directories and cannot drift.
    """
    home.mkdir(parents=True, exist_ok=True)
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    # Windows resolves Path.home() and the per-user config/data directories
    # from these, never from HOME: a test that reads them must see the sandbox
    # too, or it observes (and can write) the developer's real profile.
    for name, leaf in (
        ("APPDATA", "AppData/Roaming"),
        ("LOCALAPPDATA", "AppData/Local"),
    ):
        # Created like the XDG dirs: tools that resolve a cache directory
        # must find an existing one, not just an environment variable.
        path = home / leaf
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path)
    for name, leaf in (
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
        ("XDG_RUNTIME_DIR", "runtime"),
    ):
        path = home / leaf
        path.mkdir(mode=0o700, exist_ok=True)
        env[name] = str(path)
    # The tree-sitter language pack checks this before its platform cache
    # lookup (SHGetKnownFolderPath on Windows, where the sandboxed profile is
    # not a known folder), so the lookup is bypassed on every OS and a failed
    # probe degrades to the sandbox instead of the developer's real cache.
    env["TREE_SITTER_LANGUAGE_PACK_CACHE_DIR"] = str(home / "cache")
    env["RUSTUP_HOME"] = str(_sandbox_rustup_home(home, real_rustup_home))
    return env


def _snapshot_environment() -> dict[str, str | None]:
    return {name: os.environ.get(name) for name in _CONFIGURE_ENV_KEYS}


def _restore_environment(snapshot: Mapping[str, str | None]) -> None:
    for name, value in snapshot.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


_SESSION_SANDBOX: Path | None = None
_USER_ENV_SNAPSHOT: dict[str, str | None] | None = None
_REAL_RUSTUP_HOME: Path | None = _discover_rustup_home(os.environ)

def pytest_configure(config: pytest.Config) -> None:
    """Isolate state, operator config and user dirs *before* collection starts.

    A fixture body is too late.  Collection imports test modules, and several of
    them trigger language discovery at module scope; with
    ``AMUSSIS_TRUST_PLUGINS=1`` exported, a plugin in the developer's real
    ``.amussis/plugins/`` was executed during ``--collect-only``.  Import-time
    reads of ``Path.home()``/``XDG_*`` would likewise hit the developer's real
    profile, so the same throwaway user tree the per-test fixture builds is
    installed here, before any test module is imported.  The previous
    environment is restored by ``pytest_unconfigure`` (or rolled back here if
    setup raises).
    """
    global _SESSION_SANDBOX, _USER_ENV_SNAPSHOT, _REAL_RUSTUP_HOME
    env_snapshot = _snapshot_environment()
    previous_session = _SESSION_SANDBOX
    previous_snapshot = _USER_ENV_SNAPSHOT
    previous_real_rustup = _REAL_RUSTUP_HOME
    real_rustup = _discover_rustup_home(os.environ)
    sandbox: Path | None = None
    state_armed = False
    try:
        for name in _HOSTILE_ENV:
            os.environ.pop(name, None)
        reset_runtime_trust()
        sandbox = Path(tempfile.mkdtemp(prefix="amussis-collection-"))
        os.environ["AMUSSIS_OPERATOR_CONFIG"] = str(
            sandbox / "operator-config.json"
        )
        os.environ.update(
            _sandbox_user_environment(sandbox / "home", real_rustup)
        )
        if _hermetic_state is not None:
            state_armed = True
            _hermetic_state.install_state_write_guard()
            _hermetic_state.set_guard_active(True, test_id="<collection>")
            _hermetic_state.activate_session_sandbox(sandbox)
            # Export the sandbox marker so explicit ``env={**os.environ, ...}``
            # children inherit a *value* to attest with.  This export alone does
            # NOT make a child safe: the spawn-time audit check treats implicit
            # ``env=None`` inheritance as unattested and refuses in-tree Python
            # children (``-m amussis`` / ``-c`` probes) unless the caller passed
            # the marker explicitly via ``child_sandbox_env()``.  tmp-rooted
            # children pass on their root alone.  See ``_hermetic_state``.
        elif os.environ.get("AMUSSIS_ALLOW_UNGUARDED_TESTS") != "1":
            # The wheel fallback used to degrade *silently* to a no-op --
            # plugin execution at collection and real-.amussis writes returned
            # with no warning.  Fail loudly instead: running this suite against
            # an installed wheel without the test helper is a broken invocation,
            # not a supported mode.  ``AMUSSIS_ALLOW_UNGUARDED_TESTS=1`` is the
            # explicit opt-out for a packager that truly only wants collection.
            raise RuntimeError(
                "amussis.tests._hermetic_state is unavailable: this conftest "
                "shipped in the wheel but the test helper did not. Refusing to "
                "run the suite unguarded (real .amussis writes would be "
                "possible). Install from a source checkout, or set "
                "AMUSSIS_ALLOW_UNGUARDED_TESTS=1 to opt out explicitly."
            )
        _SESSION_SANDBOX = sandbox
        _USER_ENV_SNAPSHOT = env_snapshot
        _REAL_RUSTUP_HOME = real_rustup
    except BaseException:
        if state_armed and _hermetic_state is not None:
            if previous_session is not None:
                _hermetic_state.activate_session_sandbox(previous_session)
                _hermetic_state.set_guard_active(True, test_id="<restored>")
            else:
                _hermetic_state.set_guard_active(False)
                _hermetic_state.deactivate_session_sandbox()
        _restore_environment(env_snapshot)
        if sandbox is not None:
            _remove_sandbox_tree(sandbox)
        _SESSION_SANDBOX = previous_session
        _USER_ENV_SNAPSHOT = previous_snapshot
        _REAL_RUSTUP_HOME = previous_real_rustup
        raise

def pytest_unconfigure(config: pytest.Config) -> None:
    """Drop the collection sandbox, restore the user environment, disarm guard."""
    global _SESSION_SANDBOX, _USER_ENV_SNAPSHOT, _REAL_RUSTUP_HOME
    if _hermetic_state is not None:
        _hermetic_state.set_guard_active(False)
        _hermetic_state.deactivate_session_sandbox()
    if _SESSION_SANDBOX is not None:
        _remove_sandbox_tree(_SESSION_SANDBOX)
        _SESSION_SANDBOX = None
    if _USER_ENV_SNAPSHOT is not None:
        _restore_environment(_USER_ENV_SNAPSHOT)
        _USER_ENV_SNAPSHOT = None
    _REAL_RUSTUP_HOME = _discover_rustup_home(os.environ)


@pytest.fixture(autouse=True)
def isolated_operator_config(tmp_path: Path, monkeypatch):
    """Keep every test off the developer's real operator configuration.

    Operator-scoped settings (``trust_plugins``, ``exclude``,
    ``target_strict_score``, ``badge_path``) are read from a user-level file, so
    without this a developer who has one configured would see unrelated
    ``load_config()`` assertions fail. Autouse because the failure mode is silent:
    the value simply arrives from somewhere the test did not put it.
    """
    for name in _HOSTILE_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(
        "AMUSSIS_OPERATOR_CONFIG", str(tmp_path / "operator-config.json")
    )
    reset_runtime_trust()
    yield
    reset_runtime_trust()


@pytest.fixture(autouse=True)
def isolated_user_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Keep every test off the developer's real ``HOME``, ``XDG_*`` and ``RUSTUP_HOME``.

    Font lookup walks ``~/.local/share/fonts`` and tool caches/configs resolve
    through the XDG base directories; without this a test that reads them
    observes the developer's machine and one that writes them edits it.  Each
    test gets a throwaway tree instead.  It sits beside ``tmp_path``, not
    inside it: tests that enumerate ``tmp_path`` to prove which files a
    command wrote must not see the sandbox as an extra entry.  ``Path.home()``
    follows ``HOME`` on POSIX, so the probe in ``tests/test_hermetic_state.py``
    sees the sandbox too.

    ``RUSTUP_HOME`` stays inside the same sandbox.  Installed toolchains are
    linked into it (symlinks, or directory junctions when symlinks are
    unavailable) and rustup's ``settings.toml`` is copied, so a test that
    legitimately probes an installed Rust toolchain still finds it while new
    installs or toolchain switches land in the sandbox.  The links are not a
    hard write barrier: tests must not mutate files inside an installed
    toolchain.
    """
    home = tmp_path.parent / f"{tmp_path.name}-home"
    environment = _sandbox_user_environment(home, _REAL_RUSTUP_HOME)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    try:
        yield home
    finally:
        _remove_sandbox_tree(home)


@pytest.fixture(autouse=True)
def isolated_state_directory(tmp_path: Path, request):
    """Keep every test's state artifacts inside ``tmp_path``.

    ``plan.json``, ``progression.jsonl``, ``state-*.json`` and ``query.json``
    are resolved from ``get_state_dir()`` / ``query_file_path()``, both of which
    fall back to the real checkout when a test does not opt into
    :func:`set_project_root`.  A test that drives a command entry point writes
    those artifacts as a side effect, so without this fixture the suite edits
    the developer's own ``.amussis/`` -- it has already destroyed one.

    ``get_project_root()`` is deliberately left alone: re-rooting it would also
    re-root reads (``rel()``, discovery) and break the architecture ratchets and
    ``test_bundled_sync``, which assert on the real tree.  See
    ``amussis/tests/_hermetic_state.py`` for the measurement behind that.

    The redirect covers the resolvers someone registered; the write guard covers
    everything else by failing the test instead of corrupting the checkout.
    """
    if _hermetic_state is None:
        yield tmp_path
        return
    _hermetic_state.install_state_write_guard()
    _hermetic_state.set_guard_active(True, test_id=request.node.nodeid)
    marker = _hermetic_state.SANDBOX_ENV_MARKER
    previous_marker = os.environ.get(marker)
    try:
        sandbox = _hermetic_state.activate_state_sandbox(tmp_path)
        os.environ[marker] = str(sandbox)
        yield sandbox
    finally:
        if previous_marker is None:
            os.environ.pop(marker, None)
        else:
            os.environ[marker] = previous_marker
        _hermetic_state.set_guard_active(True, test_id="<between tests>")
        _hermetic_state.deactivate_state_sandbox()

@pytest.fixture(autouse=True)
def isolated_logging_state():
    """Undo the process-global logging a CLI invocation configures.

    ``cli.main`` calls ``configure_logging``, which attaches a stderr handler
    to the ``amussis`` logger and changes its level/propagation. A test that
    drives the CLI leaves that handler bound to its own capture stream; once
    the test ends and the stream closes, later tests write into it and fail
    depending on file order. Restoring the handlers makes order irrelevant.
    """
    logger = logging.getLogger("amussis")
    handlers = list(logger.handlers)
    level = logger.level
    propagate = logger.propagate
    yield
    for handler in list(logger.handlers):
        if handler not in handlers:
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(level)
    logger.propagate = propagate


@pytest.fixture()
def set_project_root(tmp_path: Path):
    """Set PROJECT_ROOT to tmp_path via RuntimeContext for the duration of a test."""
    ctx = RuntimeContext(project_root=tmp_path)
    with runtime_scope(ctx):
        clear_source_file_cache_for_tests()
        yield tmp_path
        clear_source_file_cache_for_tests()
