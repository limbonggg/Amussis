"""Tests for detector hook registry behavior."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.tests._hermetic_state import child_sandbox_env

import amussis.engine.hook_registry as registry_mod
from amussis.engine.detectors.test_coverage.mapping.imports import _parse_test_imports
from amussis.languages._framework.registry import state as registry_state
from amussis.engine.hook_registry import (
    get_lang_hook,
    resolve_lang_hook,
)


def _clear_lang_hooks() -> None:
    """Reset registered hooks + bootstrap state (test-only seam).

    The engine module no longer exposes a public clear; tests reset through
    the framework registry state that owns the hooks, plus the bootstrap log
    kept in this module. ``clear_hooks`` alone does not re-arm bootstrap (the
    clear seam does), so reset both here to keep each test in a fresh epoch.
    """
    registry_state.clear_hooks()
    registry_mod._reset_bootstrap_state()


def test_importing_a_detector_does_not_load_the_language_framework() -> None:
    """The hook seam must stay lazy: no language module until a hook resolves.

    ``hook_registry`` imported ``languages.framework`` at module scope, so
    importing one detector (``test_coverage/_lang_loader``) loaded the
    framework and its language plugins. The seam exists to keep that crossing
    rare and budgeted, not to make every detector import pay it.
    """
    root = Path(__file__).resolve().parents[3]
    code = (
        "import json, sys\n"
        "import amussis.engine.detectors.test_coverage._lang_loader\n"
        "before = sorted(\n"
        "    name for name in sys.modules\n"
        "    if name == 'amussis.languages' or name.startswith('amussis.languages.')\n"
        ")\n"
        "from amussis.engine.hook_registry import resolve_lang_hook\n"
        "resolve_lang_hook('python', 'test_coverage')\n"
        "print(json.dumps({\n"
        "    'before': before,\n"
        "    'framework': 'amussis.languages.framework' in sys.modules,\n"
        "}))\n"
    )

    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env={**os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    probe = json.loads(completed.stdout)
    assert probe["before"] == []
    assert probe["framework"] is True


def test_framework_clear_after_resolve_rearms_bootstrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A framework clear after a resolve re-arms language bootstrap.

    Bootstrap state is keyed to the framework registry's clear epoch, so a
    clear after any resolution resets the epoch and the next resolve runs
    ``register_hooks`` again instead of serving a stale pre-clear result.
    """
    _clear_lang_hooks()
    framework = importlib.import_module("amussis.languages.framework")
    python_lang = importlib.import_module("amussis.languages.python")
    real_register_hooks = python_lang.register_hooks
    calls = {"n": 0}

    def counting_register_hooks() -> None:
        calls["n"] += 1
        real_register_hooks()

    monkeypatch.setattr(python_lang, "register_hooks", counting_register_hooks)
    try:
        first = resolve_lang_hook("python", "test_coverage")
        assert first.status == "ok"
        assert first.hook is not None
        assert calls["n"] == 1

        framework.clear()

        second = resolve_lang_hook("python", "test_coverage")
        assert second.status == "ok"
        assert second.hook is not None
        assert hasattr(second.hook, "parse_test_import_specs")
        assert calls["n"] == 2, "clear must re-arm the bootstrap epoch"
    finally:
        _clear_lang_hooks()


def test_framework_clear_before_first_resolve_resets_stale_bootstrap_state() -> None:
    """Clearing the framework before first resolve resets stale bootstrap markers.

    A fresh process seeds stale bootstrap state, imports and clears the
    framework without resolving a hook, then resolves. The clear epoch is
    owned by the framework registry, so the stale marker is dropped, Python
    bootstraps, and a later clear re-arms it. Without the epoch check the stale
    marker survives the pre-resolve clear and the hook is reported absent.
    """
    root = Path(__file__).resolve().parents[3]
    code = (
        "import importlib, json\n"
        "import amussis.engine.hook_registry as hook_registry\n"
        "hook_registry._BOOTSTRAPPED_LANGUAGES.add('python')\n"
        "framework = importlib.import_module('amussis.languages.framework')\n"
        "python_lang = importlib.import_module('amussis.languages.python')\n"
        "calls = {'n': 0}\n"
        "real = python_lang.register_hooks\n"
        "def counting():\n"
        "    calls['n'] += 1\n"
        "    real()\n"
        "python_lang.register_hooks = counting\n"
        "framework.clear()\n"
        "first = hook_registry.resolve_lang_hook('python', 'test_coverage')\n"
        "framework.clear()\n"
        "second = hook_registry.resolve_lang_hook('python', 'test_coverage')\n"
        "print(json.dumps({\n"
        "    'statuses': [first.status, second.status],\n"
        "    'calls': calls['n'],\n"
        "}))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env={**os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {"statuses": ["ok", "ok"], "calls": 2}


def test_get_lang_hook_lazy_loads_language_hooks() -> None:
    _clear_lang_hooks()

    hook = get_lang_hook("python", "test_coverage")

    assert hook is not None
    assert hasattr(hook, "has_testable_logic")


def test_get_lang_hook_bootstraps_after_test_clear_without_reload(monkeypatch) -> None:
    importlib.import_module("amussis.languages.python")

    _clear_lang_hooks()
    monkeypatch.setattr(
        registry_mod.importlib,
        "reload",
        lambda _module: (_ for _ in ()).throw(AssertionError("reload should not be used")),
    )
    hook = get_lang_hook("python", "test_coverage")

    assert hook is not None
    assert hasattr(hook, "parse_test_import_specs")


def test_get_lang_hook_retries_after_import_failure(monkeypatch) -> None:
    """Bootstrap runs once per epoch; a registry clear is the retry boundary."""
    _clear_lang_hooks()

    sentinel = object()
    attempts = {"count": 0}
    real_import_module = importlib.import_module

    def _fake_import_module(name: str, package: str | None = None):
        if name == "amussis.languages.retrylang":
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise ImportError("transient")
            registry_state.register_lang_hooks("retrylang", test_coverage=sentinel)
            return SimpleNamespace()
        if package is None:
            return real_import_module(name)
        return real_import_module(name, package)

    monkeypatch.setattr(registry_mod.importlib, "import_module", _fake_import_module)

    assert get_lang_hook("retrylang", "test_coverage") is None
    assert get_lang_hook("retrylang", "test_coverage") is None
    assert attempts["count"] == 1
    registry_state.clear()
    assert get_lang_hook("retrylang", "test_coverage") is sentinel


def test_bootstrap_runs_module_register_entrypoint(monkeypatch) -> None:
    _clear_lang_hooks()
    sentinel = object()
    real_import_module = importlib.import_module

    class _Module:
        @staticmethod
        def register() -> None:
            registry_state.register_lang_hooks("bootstraplang", test_coverage=sentinel)

    def _fake_import_module(name: str, package: str | None = None):
        if name == "amussis.languages.bootstraplang":
            return _Module()
        if package is None:
            return real_import_module(name)
        return real_import_module(name, package)

    monkeypatch.setattr(registry_mod.importlib, "import_module", _fake_import_module)

    assert get_lang_hook("bootstraplang", "test_coverage") is sentinel


def test_resolve_lang_hook_reports_ok_for_a_registered_hook() -> None:
    _clear_lang_hooks()

    resolution = resolve_lang_hook("python", "test_coverage")

    assert resolution.status == "ok"
    assert resolution.hook is not None
    assert resolution.degraded is False


def test_resolve_lang_hook_reports_absent_when_language_defines_no_hook() -> None:
    """A language that simply has no such hook is normal and must stay silent."""
    _clear_lang_hooks()

    resolution = resolve_lang_hook("python", "no_such_hook")

    assert resolution.status == "absent"
    assert resolution.hook is None
    assert resolution.degraded is False


def test_resolve_lang_hook_reports_unavailable_on_bootstrap_failure(monkeypatch) -> None:
    _clear_lang_hooks()
    real_import_module = importlib.import_module

    def _fake_import_module(name: str, package: str | None = None):
        if name == "amussis.languages.brokenlang":
            raise ImportError("boom")
        if package is None:
            return real_import_module(name)
        return real_import_module(name, package)

    monkeypatch.setattr(registry_mod.importlib, "import_module", _fake_import_module)

    resolution = resolve_lang_hook("brokenlang", "test_coverage")

    assert resolution.status == "unavailable"
    assert resolution.degraded is True
    assert "boom" in resolution.error
    assert get_lang_hook("brokenlang", "test_coverage") is None


def test_resolve_lang_hook_reports_no_language_without_a_name() -> None:
    resolution = resolve_lang_hook(None, "test_coverage")

    assert resolution.status == "no_language"
    assert resolution.hook is None
    assert resolution.degraded is False


def test_parse_test_import_specs_hook_contract_accepts_test_path() -> None:
    """Every in-repo coverage hook accepts the engine's ``(content, test_path)`` call.

    The engine calls the hook with both arguments unconditionally; a plugin
    that still declares only ``content`` fails loudly rather than silently
    degrading the import graph. The scaffold template must teach the same
    signature so newly generated plugins start conforming.
    """
    languages = Path(__file__).resolve().parents[2] / "languages"
    hooks = sorted(
        entry.parent.name
        for entry in languages.glob("*/test_coverage.py")
    )
    assert len(hooks) == 11

    for language in hooks:
        hook = importlib.import_module(f"amussis.languages.{language}.test_coverage")
        specs = hook.parse_test_import_specs("from pkg import mod\n", "pkg/test_x.py")
        assert isinstance(specs, list)

    template = (
        Path(__file__).resolve().parents[2]
        / "app/commands/dev_scaffold_templates.py"
    ).read_text()
    assert "def parse_test_import_specs(_content: str, _test_path: str)" in template


def test_bootstrap_runs_once_per_language_per_epoch(monkeypatch) -> None:
    """An absent-hook miss must not re-run register_hooks on every resolve.

    Detectors resolve hooks once per file; a language defining the entrypoint
    but not the requested hook used to re-bootstrap per file. A registry
    clear re-arms bootstrap (the counting module runs again exactly once).
    """
    _clear_lang_hooks()
    calls = {"n": 0}
    sentinel = object()
    real_import_module = importlib.import_module

    class _Module:
        @staticmethod
        def register_hooks() -> None:
            calls["n"] += 1
            registry_state.register_lang_hooks("countlang", test_coverage=sentinel)

    def _fake_import_module(name: str, package: str | None = None):
        if name == "amussis.languages.countlang":
            return _Module()
        if package is None:
            return real_import_module(name)
        return real_import_module(name, package)

    monkeypatch.setattr(registry_mod.importlib, "import_module", _fake_import_module)

    assert get_lang_hook("countlang", "no_such_hook") is None
    assert get_lang_hook("countlang", "no_such_hook") is None
    assert calls["n"] == 1

    registry_state.clear()
    assert get_lang_hook("countlang", "no_such_hook") is None
    assert get_lang_hook("countlang", "no_such_hook") is None
    assert calls["n"] == 2


def test_failed_bootstrap_replays_unavailable_without_rerunning(monkeypatch) -> None:
    """A failed bootstrap still reports unavailable, never a false absent."""
    _clear_lang_hooks()
    attempts = {"n": 0}
    real_import_module = importlib.import_module

    def _fake_import_module(name: str, package: str | None = None):
        if name == "amussis.languages.failretrylang":
            attempts["n"] += 1
            raise ImportError("boom-once")
        if package is None:
            return real_import_module(name)
        return real_import_module(name, package)

    monkeypatch.setattr(registry_mod.importlib, "import_module", _fake_import_module)

    first = resolve_lang_hook("failretrylang", "test_coverage")
    second = resolve_lang_hook("failretrylang", "test_coverage")
    assert first.status == second.status == "unavailable"
    assert second.error == first.error == "boom-once"
    assert attempts["n"] == 1


def test_legacy_parse_test_import_specs_hook_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plugin hook without the test-path parameter fails at the engine call."""
    test_file = tmp_path / "test_x.py"
    test_file.write_text("from mymod import func\n")
    legacy_hooks: dict[str, object] = {
        "test_coverage": SimpleNamespace(parse_test_import_specs=lambda content: [])
    }
    monkeypatch.setitem(registry_state._STATE.hooks, "legacyhooklang", legacy_hooks)

    with pytest.raises(TypeError):
        _parse_test_imports(str(test_file), set(), {}, "legacyhooklang")
