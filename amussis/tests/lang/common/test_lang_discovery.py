"""Focused tests for language discovery state handling."""

from __future__ import annotations

import importlib
import logging
import sys
import types
from pathlib import Path

import pytest

import amussis.languages._framework.registry.discovery as discovery_mod
import amussis.languages._framework.registry.state as registry_state
from amussis.languages._framework.registry.discovery import load_all, raise_load_errors
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.registry import DETECTORS, DetectorMeta, register_detector
from amussis.engine._scoring.policy.core import (
    DETECTOR_SCORING_POLICIES,
    DetectorScoringPolicy,
    register_scoring_policy,
)

logger = logging.getLogger(__name__)


@pytest.fixture(autouse=True)
def _registry_restored_on_failure():
    """Reset+load_all in teardown, even when the test body fails.

    The reset tests end with a manual ``reset_runtime_state(); load_all()``
    pair; an assertion failure between the two left the process registry
    empty for every later test, presenting as unrelated failures elsewhere.
    This autouse fixture snapshots the registry and restores it in a
    ``finally``, so a failing reset test fails *itself*, loudly, and nothing
    downstream inherits the empty registry.  Tests that already restore
    explicitly are unaffected (restore is idempotent via load_all).
    """
    yield
    try:
        # Only restore when the registry was actually emptied mid-test (the
        # failure-unsafe shape).  A healthy test -- including the fake-
        # importer tests, whose monkeypatched import still owns loading --
        # already ends with a populated registry or restores explicitly;
        # an unconditional reset+load here would re-fire plugin bodies
        # under a still-patched importer and corrupt the next test.
        if not registry_state.all_keys():
            discovery_mod.reset_runtime_state()
            discovery_mod.load_all()
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        # Teardown must never mask the test's own failure; record the
        # restore failure without letting it replace the test outcome.
        log_best_effort_failure(logger, "restore language registry after test teardown", exc)


def test_raise_load_errors_includes_module_name_and_exception_type(monkeypatch):
    monkeypatch.setattr(registry_state._STATE, "load_errors", {".dummy": ImportError("boom")})

    with pytest.raises(ImportError, match=r"\.dummy: ImportError: boom"):
        raise_load_errors()


def test_raise_load_errors_noop_when_no_errors(monkeypatch):
    monkeypatch.setattr(registry_state._STATE, "load_errors", {})
    raise_load_errors()
    assert registry_state.get_load_errors() == {}


def test_load_all_uses_plugin_file_naming_convention(monkeypatch, tmp_path):
    plugin_file = tmp_path / "plugin_rust.py"
    helper_file = tmp_path / "policy.py"
    plugin_file.write_text("# plugin placeholder\n")
    helper_file.write_text("# helper placeholder\n")

    imported: list[str] = []

    def fake_import_module(name, package=None):
        imported.append(name)
        return object()

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    registry_state.set_load_attempted(False)
    registry_state.set_load_errors({})

    load_all()
    assert ".plugin_rust" in imported
    assert ".policy" not in imported
    assert registry_state.was_load_attempted() is True
    assert registry_state.get_load_errors() == {}
    assert len(imported) == 1


def test_load_all_retries_when_prior_attempt_left_empty_registry(monkeypatch, tmp_path):
    plugin_file = tmp_path / "plugin_retry.py"
    plugin_file.write_text("# plugin placeholder\n")

    imported: list[str] = []

    def fake_import_module(name, package=None):
        imported.append(name)
        return object()

    saved_registry = dict(registry_state.all_items())
    saved_attempted = registry_state.was_load_attempted()
    saved_errors = dict(registry_state.get_load_errors())

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))

    try:
        registry_state.clear()
        registry_state.set_load_attempted(True)
        registry_state.set_load_errors({".stale": RuntimeError("old")})

        load_all()
        assert ".plugin_retry" in imported
        assert registry_state.was_load_attempted() is True
        assert registry_state.get_load_errors() == {}
    finally:
        registry_state.clear()
        for name, cfg in saved_registry.items():
            registry_state.register(name, cfg)
        registry_state.set_load_attempted(saved_attempted)
        registry_state.set_load_errors(saved_errors)


def test_load_all_calls_module_register_entrypoint(monkeypatch, tmp_path):
    pkg_dir = tmp_path / "python"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("# package placeholder\n")

    imported: list[str] = []
    registered: list[str] = []

    class _Module:
        def __init__(self, name: str) -> None:
            self._name = name

        def register(self) -> None:
            registered.append(self._name)

    def fake_import_module(name, package=None):
        imported.append(name)
        return _Module(name)

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    registry_state.set_load_attempted(False)
    registry_state.set_load_errors({})

    load_all()
    assert ".python" in imported
    assert ".python" in registered


def test_load_all_is_idempotent_and_keeps_spec_only_languages():
    """A repeated ``load_all`` must not shrink the registry.

    Spec-only plugins register through an import-time side effect -- the
    ``declare_treesitter(...)`` call in the package ``__init__`` -- not a
    ``register()`` entrypoint, so a destructive reload would lose them.
    ``luau`` is generic enough that a broken path reliably dropped it.
    """
    discovery_mod.load_all()

    registered = registry_state.all_keys()
    assert "python" in registered
    assert "typescript" in registered
    assert "luau" in registered

    discovery_mod.raise_load_errors()
    assert registry_state.get_load_errors() == {}

    discovery_mod.load_all()
    assert "luau" in registry_state.all_keys()


def test_user_plugins_trusted_only_swallows_config_load_failures(monkeypatch):
    monkeypatch.delenv("AMUSSIS_TRUST_PLUGINS", raising=False)

    assert (
        discovery_mod._user_plugins_trusted(
            load_config_fn=lambda: (_ for _ in ()).throw(ValueError("bad config"))
        )
        is False
    )

    with pytest.raises(RuntimeError, match="boom"):
        discovery_mod._user_plugins_trusted(
            load_config_fn=lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        )


def test_load_all_propagates_unexpected_user_plugin_errors(monkeypatch, tmp_path):
    plugins_dir = tmp_path / ".amussis" / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "local_plugin.py").write_text("x = 1\n")

    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    monkeypatch.setattr(discovery_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(discovery_mod, "_user_plugins_trusted", lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("plugin gate crash")))

    registry_state.set_load_attempted(False)
    registry_state.set_load_errors({})
    with pytest.raises(RuntimeError, match="plugin gate crash"):
        load_all()


def test_user_plugin_discovery_is_direct_child_only(monkeypatch, tmp_path):
    """Nested plugin files are neither executed nor counted as user plugins.

    Containment pruning treats ordinary subdirectories of ``.amussis/plugins``
    -- a ``vendor/`` tree included -- as inert: the state-directory hardening
    prunes them because discovery reads direct ``*.py`` entries only
    (``glob("*.py")``) and nothing is written through them.  A recursive walk
    would turn those pruned subdirectories into an unchecked execution path,
    so this pins the boundary -- and proves the direct-child case still runs,
    so the tripwire cannot pass by never executing anything.
    """
    monkeypatch.setenv("AMUSSIS_TRUST_PLUGINS", "1")

    plugins_dir = tmp_path / ".amussis" / "plugins"
    nested_plugin = plugins_dir / "vendor" / "nested" / "nested_plugin.py"
    nested_plugin.parent.mkdir(parents=True)
    marker = tmp_path / "plugin_executed.marker"
    body = (
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('executed', encoding='utf-8')\n"
    )
    nested_plugin.write_text(body, encoding="utf-8")
    assert nested_plugin.is_file()

    failures: dict[str, BaseException] = {}
    discovery_mod._load_user_plugins(plugins_dir, failures)

    assert failures == {}
    assert not marker.exists(), "a nested plugin must never be executed"
    assert discovery_mod.user_plugins_present(tmp_path) is False

    (plugins_dir / "direct_plugin.py").write_text(body, encoding="utf-8")

    discovery_mod._load_user_plugins(plugins_dir, failures)

    assert failures == {}
    assert marker.exists(), "a direct plugin must execute"
    assert discovery_mod.user_plugins_present(tmp_path) is True


def test_reset_runtime_state_clears_registry_and_hooks():
    registry_state.register("python", object())
    registry_state.register_hook("python", "test_coverage", object())

    discovery_mod.reset_runtime_state()

    assert registry_state.all_keys() == []
    assert registry_state.get_hook("python", "test_coverage") is None
    stale_modules = getattr(discovery_mod, "_STALE_PLUGIN_MODULES", None)
    if stale_modules is not None:
        assert stale_modules

    # Teardown: the paired reset boundary restores every registry -- language,
    # hook, detector and scoring-policy -- once load_all re-fires plugin bodies.
    discovery_mod.reset_runtime_state()
    discovery_mod.load_all()


def test_builtin_plugin_unexpected_error_degrades_per_plugin(
    monkeypatch, tmp_path, caplog
):
    """A first-party plugin raising outside the narrow set costs only itself.

    Built-in plugins are trusted code: one broken package must be recorded in
    ``get_load_errors()`` and logged, while the remaining plugins still load.
    """
    (tmp_path / "pkg_broken").mkdir()
    (tmp_path / "pkg_broken" / "__init__.py").write_text("# broken\n")
    (tmp_path / "pkg_ok").mkdir()
    (tmp_path / "pkg_ok" / "__init__.py").write_text("# ok\n")

    imported: list[str] = []

    def fake_import_module(name, package=None):
        imported.append(name)
        if name == ".pkg_broken":
            raise AttributeError("boom")
        return object()

    saved_registry = dict(registry_state.all_items())
    saved_attempted = registry_state.was_load_attempted()
    saved_errors = dict(registry_state.get_load_errors())

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    monkeypatch.setattr(discovery_mod, "get_project_root", lambda: tmp_path)

    try:
        registry_state.clear()
        registry_state.set_load_attempted(False)
        registry_state.set_load_errors({})

        with caplog.at_level(
            logging.WARNING,
            logger="amussis.languages._framework.registry.discovery",
        ):
            load_all()

        assert ".pkg_ok" in imported
        assert ".pkg_broken" in registry_state.get_load_errors()
        assert registry_state.was_load_attempted() is True
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert any(".pkg_broken" in r.getMessage() for r in warnings)
    finally:
        registry_state.clear()
        for name, cfg in saved_registry.items():
            registry_state.register(name, cfg)
        registry_state.set_load_attempted(saved_attempted)
        registry_state.set_load_errors(saved_errors)


def test_abort_rolls_back_attempted_and_preserves_failures(monkeypatch, tmp_path):
    """An escaping error mid-load leaves the registry retryable.

    The per-module guards cannot catch everything -- discovery itself, or the
    user-plugin trust gate -- and user plugins deliberately keep the narrow
    set.  When such an error escapes, the marker must be cleared and the
    failures collected so far stored, or every later ``load_all`` would
    short-circuit on a partial registry and misreport the missing languages as
    merely "Unknown".
    """
    (tmp_path / "pkg_bad").mkdir()
    (tmp_path / "pkg_bad" / "__init__.py").write_text("# bad\n")
    (tmp_path / "pkg_good").mkdir()
    (tmp_path / "pkg_good" / "__init__.py").write_text("# good\n")

    imported: list[str] = []

    class _Registers:
        def __init__(self, lang_name: str) -> None:
            self._lang_name = lang_name

        def register(self) -> None:
            registry_state.register(self._lang_name, object())

    def fake_import_module(name, package=None):
        imported.append(name)
        if name == ".pkg_bad":
            raise ImportError("recorded before the abort")
        return _Registers("pkg_good_lang")

    def crashing_project_root():
        raise RuntimeError("discovery aborted")

    saved_registry = dict(registry_state.all_items())
    saved_attempted = registry_state.was_load_attempted()
    saved_errors = dict(registry_state.get_load_errors())

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    monkeypatch.setattr(discovery_mod, "get_project_root", crashing_project_root)

    try:
        registry_state.clear()
        registry_state.set_load_attempted(False)
        registry_state.set_load_errors({})

        with pytest.raises(RuntimeError, match="discovery aborted"):
            load_all()

        assert ".pkg_good" in imported
        assert ".pkg_bad" in registry_state.get_load_errors()
        assert registry_state.was_load_attempted() is False
        assert registry_state.is_registered("pkg_good_lang")

        monkeypatch.setattr(discovery_mod, "get_project_root", lambda: tmp_path)
        imported.clear()
        load_all()
        assert ".pkg_good" in imported
        assert registry_state.was_load_attempted() is True
    finally:
        registry_state.clear()
        for name, cfg in saved_registry.items():
            registry_state.register(name, cfg)
        registry_state.set_load_attempted(saved_attempted)
        registry_state.set_load_errors(saved_errors)


def test_user_plugin_attribute_error_rolls_back_for_retry(monkeypatch, tmp_path):
    """An untrusted plugin's unexpected error aborts the load, then retries.

    User plugins keep the narrow ``_PLUGIN_IMPORT_ERRORS`` set, so an
    ``AttributeError`` escapes ``load_all``.  The finally-block must clear the
    load-attempted marker and keep the failures collected earlier, so the next
    call re-runs discovery instead of reporting unloaded languages as unknown.
    """
    plugins_dir = tmp_path / ".amussis" / "plugins"
    plugins_dir.mkdir(parents=True)
    bad_plugin = plugins_dir / "bad_plugin.py"
    bad_plugin.write_text("raise AttributeError('plugin boom')\n")
    (tmp_path / "pkg_recorded").mkdir()
    (tmp_path / "pkg_recorded" / "__init__.py").write_text("# recorded\n")
    (tmp_path / "pkg_good").mkdir()
    (tmp_path / "pkg_good" / "__init__.py").write_text("# good\n")

    imported: list[str] = []

    class _Registers:
        def __init__(self, lang_name: str) -> None:
            self._lang_name = lang_name

        def register(self) -> None:
            registry_state.register(self._lang_name, object())

    def fake_import_module(name, package=None):
        imported.append(name)
        if name == ".pkg_recorded":
            raise ImportError("earlier failure")
        return _Registers("pkg_good_lang")

    class _Allowed:
        def __init__(self, path) -> None:
            self.allowed = True
            self.message = "allowed"
            self.resolved = str(path)
            self.source = Path(path).read_bytes()

    saved_registry = dict(registry_state.all_items())
    saved_attempted = registry_state.was_load_attempted()
    saved_errors = dict(registry_state.get_load_errors())

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    monkeypatch.setattr(discovery_mod, "get_project_root", lambda: tmp_path)
    monkeypatch.setattr(discovery_mod, "_user_plugins_trusted", lambda **_kwargs: True)
    monkeypatch.setattr(
        discovery_mod, "plugin_trust_decision", lambda _path: _Allowed(_path)
    )

    try:
        registry_state.clear()
        registry_state.set_load_attempted(False)
        registry_state.set_load_errors({})

        with pytest.raises(AttributeError, match="plugin boom"):
            load_all()

        assert ".pkg_recorded" in registry_state.get_load_errors()
        assert registry_state.was_load_attempted() is False
        assert registry_state.is_registered("pkg_good_lang")

        bad_plugin.unlink()
        imported.clear()
        load_all()
        assert ".pkg_good" in imported
        assert registry_state.was_load_attempted() is True
    finally:
        registry_state.clear()
        for name, cfg in saved_registry.items():
            registry_state.register(name, cfg)
        registry_state.set_load_attempted(saved_attempted)
        registry_state.set_load_errors(saved_errors)


def test_reset_runtime_state_restores_import_time_registrations():
    """A reset must not strand the plugins that register as an import side effect.

    Registration for most shipped plugins happens when the package body runs
    (``generic_tool_lang(...)``), not through an explicit ``register()``
    entrypoint.  Clearing the registry while those packages stay cached in
    ``sys.modules`` made the next ``load_all`` re-run only the eight packages
    that expose ``register()``: 23 of 31 languages never came back.
    """
    discovery_mod.reset_runtime_state()
    discovery_mod.load_all()
    before = set(registry_state.all_keys())
    assert {"luau", "lua", "ruby"} <= before
    python_module = sys.modules["amussis.languages.python"]

    discovery_mod.reset_runtime_state()
    assert registry_state.all_keys() == []
    assert sys.modules["amussis.languages.python"] is python_module

    discovery_mod.load_all()
    assert set(registry_state.all_keys()) == before
    assert registry_state.get_load_errors() == {}
    assert registry_state.get_hook("python", "test_coverage") is not None
    assert registry_state.get_hook("javascript", "test_coverage") is not None
    assert sys.modules["amussis.languages.python"] is python_module
    assert python_module.detectors is sys.modules["amussis.languages.python.detectors"]


def test_reset_runtime_state_drops_and_restores_plugin_registered_detectors():
    """Plugin-registered detectors and policies leave on reset, return on load.

    The detector and scoring-policy resets restore import-time snapshots taken
    before any plugin body ran, so reset alone strands entries such as
    ``ktlint_violation`` that plugins register as an import side effect.
    ``reset_runtime_state()`` paired with ``load_all()`` is the one public
    reset entry point: the reload re-fires those bodies and the entries return.
    """
    plugin_entries = ("ktlint_violation", "air_format", "credo_issue")

    load_all()
    # 69, not 74: julia_format and the five compiler-as-linter detectors
    # (scalac_warning, zig_error, nim_error, ocaml_error, fsharp_error)
    # were removed with their tool specs; those plugins are structural-only.
    assert len(DETECTORS) == 69
    assert len(DETECTOR_SCORING_POLICIES) == 69
    for name in plugin_entries:
        assert name in DETECTORS
        assert name in DETECTOR_SCORING_POLICIES

    probe = "_reset_hook_probe_detector"
    register_detector(
        DetectorMeta(
            name=probe,
            display="probe",
            dimension="Code quality",
            action_type="manual_fix",
            guidance="reset hook probe",
        )
    )
    register_scoring_policy(
        DetectorScoringPolicy(
            detector=probe,
            dimension="Code quality",
            tier=3,
            file_based=False,
        )
    )
    assert len(DETECTORS) == 70
    assert len(DETECTOR_SCORING_POLICIES) == 70
    assert probe in DETECTORS
    assert probe in DETECTOR_SCORING_POLICIES

    discovery_mod.reset_runtime_state()

    assert len(DETECTORS) == 50
    assert len(DETECTOR_SCORING_POLICIES) == 50
    assert probe not in DETECTORS
    assert probe not in DETECTOR_SCORING_POLICIES
    for name in plugin_entries:
        assert name not in DETECTORS
        assert name not in DETECTOR_SCORING_POLICIES

    discovery_mod.load_all()

    assert len(DETECTORS) == 69
    assert len(DETECTOR_SCORING_POLICIES) == 69
    for name in plugin_entries:
        assert name in DETECTORS
        assert name in DETECTOR_SCORING_POLICIES


def test_reset_runtime_state_reloads_plugin_bodies_for_the_next_load(
    monkeypatch, tmp_path
):
    """Reset marks the loaded plugins stale, so the next load re-runs their body.

    Hermetic form of the catalogue check above: the fake packages register only
    when their body executes, exactly like the shipped plugins, and the fake
    importer caches them in ``sys.modules`` the same way.  A reset that left
    them cached would bring back only the entrypoint plugin.
    """
    (tmp_path / "pkg_sideeffect").mkdir()
    (tmp_path / "pkg_sideeffect" / "__init__.py").write_text("# body registers\n")
    (tmp_path / "pkg_entrypoint").mkdir()
    (tmp_path / "pkg_entrypoint" / "__init__.py").write_text("# exposes register()\n")

    bodies_run: list[str] = []

    def _run_body(module: types.ModuleType) -> types.ModuleType:
        bodies_run.append(module.__name__)
        if module.__name__.endswith("pkg_sideeffect"):
            registry_state.register("pkg_sideeffect_lang", object())
        else:

            def register() -> None:
                registry_state.register("pkg_entrypoint_lang", object())

            module.register = register
        return module

    def fake_import_module(name, package=None):
        full_name = f"{package}{name}"
        cached = sys.modules.get(full_name)
        if cached is not None:
            return cached
        module = sys.modules[full_name] = types.ModuleType(full_name)
        return _run_body(module)

    def fake_reload(module):
        assert module.__name__ in sys.modules
        return _run_body(module)

    saved_registry = dict(registry_state.all_items())
    saved_attempted = registry_state.was_load_attempted()
    saved_errors = dict(registry_state.get_load_errors())
    stale_modules = getattr(discovery_mod, "_STALE_PLUGIN_MODULES", None)
    saved_stale = set(stale_modules) if stale_modules is not None else set()

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(importlib, "reload", fake_reload)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    monkeypatch.setattr(discovery_mod, "get_project_root", lambda: tmp_path)

    try:
        registry_state.clear()
        registry_state.set_load_attempted(False)
        registry_state.set_load_errors({})

        load_all()
        assert {"pkg_sideeffect_lang", "pkg_entrypoint_lang"} <= set(
            registry_state.all_keys()
        )
        assert len(bodies_run) == 2

        discovery_mod.reset_runtime_state()
        assert registry_state.all_keys() == []
        assert len(bodies_run) == 2

        load_all()
        assert registry_state.is_registered("pkg_sideeffect_lang")
        assert registry_state.is_registered("pkg_entrypoint_lang")
        assert bodies_run[2:] == [
            "amussis.languages.pkg_entrypoint",
            "amussis.languages.pkg_sideeffect",
        ]
        load_all()
        assert len(bodies_run) == 4
    finally:
        sys.modules.pop("amussis.languages.pkg_sideeffect", None)
        sys.modules.pop("amussis.languages.pkg_entrypoint", None)
        if stale_modules is not None:
            stale_modules.clear()
            stale_modules.update(saved_stale)
        registry_state.clear()
        for name, cfg in saved_registry.items():
            registry_state.register(name, cfg)
        registry_state.set_load_attempted(saved_attempted)
        registry_state.set_load_errors(saved_errors)


def test_plugin_failing_on_unloaded_dependency_gets_one_second_chance(
    monkeypatch, tmp_path, caplog
):
    """A per-plugin failure must not be permanent when a retry would succeed.

    A plugin body may consult the registry (``get_lang``, a spec lookup,
    another plugin's lazily-registered state), and a plugin that sorts before
    its dependency legitimately fails while the sweep is still running.  The
    recorded failure then made every later ``load_all`` short-circuit on the
    populated registry, so the language stayed unregistered for the rest of the
    process while a WARNING blamed a broken install.

    The retry is bounded to one second chance per sweep: the permanently broken
    plugin in this sweep is attempted exactly twice, and a second ``load_all``
    attempts nothing at all.
    """
    for name in ("aaa_dependent", "mmm_broken", "zzz_dependency"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_text(f"# {name}\n")

    attempts: list[str] = []

    def fake_import_module(name, package=None):
        attempts.append(name)
        if name == ".mmm_broken":
            raise AttributeError("genuinely broken")
        if name == ".zzz_dependency":
            registry_state.register("zzz_lang", object())
        elif name == ".aaa_dependent":
            if not registry_state.is_registered("zzz_lang"):
                raise KeyError("zzz_lang")
            registry_state.register("aaa_lang", object())
        return types.ModuleType(f"{package}{name}")

    saved_registry = dict(registry_state.all_items())
    saved_attempted = registry_state.was_load_attempted()
    saved_errors = dict(registry_state.get_load_errors())

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    monkeypatch.setattr(discovery_mod, "get_project_root", lambda: tmp_path)

    try:
        registry_state.clear()
        registry_state.set_load_attempted(False)
        registry_state.set_load_errors({})

        with caplog.at_level(
            logging.WARNING,
            logger="amussis.languages._framework.registry.discovery",
        ):
            load_all()

        assert registry_state.is_registered("zzz_lang")
        assert registry_state.is_registered("aaa_lang")
        assert set(registry_state.get_load_errors()) == {".mmm_broken"}
        assert attempts == [
            ".aaa_dependent",
            ".mmm_broken",
            ".zzz_dependency",
            ".aaa_dependent",
            ".mmm_broken",
        ]
        warnings = [
            r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
        ]
        assert any(".mmm_broken" in message for message in warnings)
        assert not any(".aaa_dependent" in message for message in warnings)

        load_all()
        assert len(attempts) == 5
    finally:
        registry_state.clear()
        for name, cfg in saved_registry.items():
            registry_state.register(name, cfg)
        registry_state.set_load_attempted(saved_attempted)
        registry_state.set_load_errors(saved_errors)


def test_single_plugin_load_after_reset_keeps_the_rest_loadable():
    """A reset can be followed by one plugin load, not only by a full sweep.

    ``auto_detect_lang`` answers a cold registry from the static marker table
    through ``load_single_plugin`` (resolution.py:156), so this is a real
    sequence: reset, one plugin, then the sweep.  The single load must
    re-register its own language without spending the invalidation the
    remaining plugins still need -- a shared marker consumed wholesale would
    leave the sweep trusting cached bodies that never re-fired.
    """
    discovery_mod.reset_runtime_state()
    discovery_mod.load_all()
    before = set(registry_state.all_keys())
    assert {"luau", "lua", "ruby"} <= before

    try:
        discovery_mod.reset_runtime_state()
        assert registry_state.all_keys() == []

        assert discovery_mod.load_single_plugin("python") is True
        assert registry_state.is_registered("python")
        stale = getattr(discovery_mod, "_STALE_PLUGIN_MODULES", None)
        if stale is not None:
            assert ".python" not in stale
            assert stale

        discovery_mod.load_all()
        assert set(registry_state.all_keys()) == before
        assert registry_state.get_load_errors() == {}
        assert not stale
    finally:
        discovery_mod.reset_runtime_state()
        discovery_mod.load_all()


def test_load_all_restores_full_catalogue_after_state_clear():
    """A bare ``state.clear()`` must not strand import-time registrations.

    ``clear()`` empties the registry but cannot un-import the plugin
    packages whose bodies populated it: the next ``load_all`` re-imports
    the cached modules as no-ops, so only the plugins exposing a
    ``register()`` entrypoint used to come back.  The invariant is
    relational, not a literal list: every language registered before the
    clear must be registered after it.
    """
    discovery_mod.reset_runtime_state()
    discovery_mod.load_all()
    before = set(registry_state.all_keys())

    try:
        registry_state.clear()
        assert registry_state.all_keys() == []

        discovery_mod.load_all()
        assert set(registry_state.all_keys()) == before
    finally:
        discovery_mod.reset_runtime_state()
        discovery_mod.load_all()
