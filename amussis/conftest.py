"""Shared pytest fixtures for amussis test suite."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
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

_SESSION_SANDBOX: Path | None = None

def pytest_configure(config: pytest.Config) -> None:
    """Isolate state and operator config *before* collection starts.

    A fixture body is too late.  Collection imports test modules, and several of
    them trigger language discovery at module scope; with
    ``AMUSSIS_TRUST_PLUGINS=1`` exported, a plugin in the developer's real
    ``.amussis/plugins/`` was executed during ``--collect-only``.  This hook
    runs before any test module is imported, so the sandbox is already in place.
    """
    global _SESSION_SANDBOX
    for name in _HOSTILE_ENV:
        os.environ.pop(name, None)
    reset_runtime_trust()
    _SESSION_SANDBOX = Path(tempfile.mkdtemp(prefix="amussis-collection-"))
    os.environ["AMUSSIS_OPERATOR_CONFIG"] = str(
        _SESSION_SANDBOX / "operator-config.json"
    )
    if _hermetic_state is not None:
        _hermetic_state.install_state_write_guard()
        _hermetic_state.set_guard_active(True, test_id="<collection>")
        _hermetic_state.activate_session_sandbox(_SESSION_SANDBOX)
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

def pytest_unconfigure(config: pytest.Config) -> None:
    """Drop the collection sandbox and disarm the guard."""
    global _SESSION_SANDBOX
    if _hermetic_state is not None:
        _hermetic_state.set_guard_active(False)
        _hermetic_state.deactivate_session_sandbox()
    if _SESSION_SANDBOX is not None:
        shutil.rmtree(_SESSION_SANDBOX, ignore_errors=True)
        _SESSION_SANDBOX = None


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
    """Keep every test off the developer's real ``HOME`` and ``XDG_*`` dirs.

    Font lookup walks ``~/.local/share/fonts`` and tool caches/configs resolve
    through the XDG base directories; without this a test that reads them
    observes the developer's machine and one that writes them edits it.  Each
    test gets a throwaway tree instead.  It sits beside ``tmp_path``, not
    inside it: tests that enumerate ``tmp_path`` to prove which files a
    command wrote must not see the sandbox as an extra entry.  ``Path.home()``
    follows ``HOME`` on POSIX, so the probe in ``tests/test_hermetic_state.py``
    sees the sandbox too.

    One deliberate exception: ``RUSTUP_HOME`` is preserved (or derived from
    the real home when unset) so a test that legitimately probes an installed
    Rust toolchain still finds it.  It is read-only toolchain discovery -- the
    sandbox ``HOME`` still governs every config, cache and write path.
    """
    real_home = Path.home()
    home = tmp_path.parent / f"{tmp_path.name}-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # Windows resolves Path.home() and the per-user config/data directories
    # from these, never from HOME: a test that reads them must see the sandbox
    # too, or it observes (and can write) the developer's real profile.
    monkeypatch.setenv("USERPROFILE", str(home))
    for name, leaf in (
        ("APPDATA", "AppData/Roaming"),
        ("LOCALAPPDATA", "AppData/Local"),
    ):
        # Created like the XDG dirs: tools that resolve a cache directory
        # must find an existing one, not just an environment variable.
        path = home / leaf
        path.mkdir(parents=True)
        monkeypatch.setenv(name, str(path))
    rustup_home = Path(os.environ.get("RUSTUP_HOME") or real_home / ".rustup")
    if rustup_home.is_dir():
        monkeypatch.setenv("RUSTUP_HOME", str(rustup_home))
    for name, leaf in (
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
        ("XDG_RUNTIME_DIR", "runtime"),
    ):
        path = home / leaf
        path.mkdir(mode=0o700)
        monkeypatch.setenv(name, str(path))
    # The tree-sitter language pack checks this before its platform cache
    # lookup (SHGetKnownFolderPath on Windows, where the sandboxed profile is
    # not a known folder), so the lookup is bypassed on every OS and a failed
    # probe degrades to the sandbox instead of the developer's real cache.
    monkeypatch.setenv(
        "TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", str(home / "cache")
    )
    return home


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
