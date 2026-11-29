"""Shared pytest fixtures for amussis test suite."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from amussis.base.config.trust import reset_runtime_trust
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.base.discovery.source import clear_source_file_cache_for_tests
from amussis.tests._hermetic_state import (
    activate_session_sandbox,
    activate_state_sandbox,
    deactivate_session_sandbox,
    deactivate_state_sandbox,
    install_state_write_guard,
    set_guard_active,
)

#: Environment variables that let a developer's own setup reach into the suite.
#:
#: ``AMUSSIS_TRUST_PLUGINS`` is the dangerous one: four test modules call
#: ``load_all()`` at module scope, which runs during **collection** -- before any
#: fixture body -- and that variable makes plugin discovery execute
#: ``<project root>/.amussis/plugins/*.py``.  The others re-root paths or read
#: the developer's real operator config.
_HOSTILE_ENV = (
    "AMUSSIS_TRUST_PLUGINS",
    "AMUSSIS_ROOT",
    "AMUSSIS_OPERATOR_CONFIG",
    "AMUSSIS_LOG_LEVEL",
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
    # Popping the env var is not enough: ``trust.py`` caches the decision in
    # ``_RUNTIME_TRUST_ALL``, which ``--trust-plugins`` / ``set_runtime_trust``
    # can arm in this process before the hook runs.
    reset_runtime_trust()
    _SESSION_SANDBOX = Path(tempfile.mkdtemp(prefix="amussis-collection-"))
    os.environ["AMUSSIS_OPERATOR_CONFIG"] = str(
        _SESSION_SANDBOX / "operator-config.json"
    )
    install_state_write_guard()
    set_guard_active(True, test_id="<collection>")
    activate_session_sandbox(_SESSION_SANDBOX)

def pytest_unconfigure(config: pytest.Config) -> None:
    """Drop the collection sandbox and disarm the guard."""
    global _SESSION_SANDBOX
    set_guard_active(False)
    deactivate_session_sandbox()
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
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(tmp_path / "operator-config.json"))
    monkeypatch.delenv("AMUSSIS_TRUST_PLUGINS", raising=False)
    monkeypatch.delenv("AMUSSIS_LOG_LEVEL", raising=False)
    # AMUSSIS_ROOT re-roots every path resolution (rel(), resolve_scan_file(),
    # get_project_root()), so a developer who exported it -- which the CLI itself
    # tells them to do -- would see every tmp_path file filtered out as
    # out-of-tree. Measured: 58 failures across 23 modules with it set.
    monkeypatch.delenv("AMUSSIS_ROOT", raising=False)
    reset_runtime_trust()
    yield
    reset_runtime_trust()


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
    install_state_write_guard()
    set_guard_active(True, test_id=request.node.nodeid)
    try:
        yield activate_state_sandbox(tmp_path)
    finally:
        # Stay armed between tests.  Teardown and the next test's setup run
        # outside any test body, but they are still inside the session, and a
        # write there corrupts the checkout exactly as much.  Only
        # ``pytest_unconfigure`` disarms the guard.
        set_guard_active(True, test_id="<between tests>")
        deactivate_state_sandbox()

@pytest.fixture()
def set_project_root(tmp_path: Path):
    """Set PROJECT_ROOT to tmp_path via RuntimeContext for the duration of a test."""
    ctx = RuntimeContext(project_root=tmp_path)
    with runtime_scope(ctx):
        clear_source_file_cache_for_tests()
        yield tmp_path
        clear_source_file_cache_for_tests()
