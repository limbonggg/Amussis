"""Drift + behaviour tests for the static language marker manifest.

``auto_detect_lang`` answers a single-marker project from
``registry/lang_markers.py`` without importing every plugin.  That shortcut is
only safe if the table is the registry, so this file pins both halves:

* ``test_lang_markers_matches_registry`` — the table equals every plugin's
  ``detect_markers`` (a fresh interpreter, because the registry is
  process-wide and other tests register throwaway plugins into it);
* the ``*_static_*`` / ``*_fallback_*`` tests — the shortcut fires only for a
  cold registry with exactly one match, and every other input still reaches
  ``load_all()``.

Two kinds of test here, deliberately separated:

* **routing** tests stub ``load_single_plugin``/``load_all`` and assert *which
  path* ran.  They must not depend on import mechanics, because a plugin module
  already in ``sys.modules`` cannot be re-registered by ``clear()`` — its
  registration was an import-time side effect.  In a full-suite run every
  plugin is long since imported, so a routing test that relied on a real import
  would fail for a reason unrelated to the shortcut.
* **mechanism** tests run in a fresh interpreter, the only state where "import
  one plugin" and "import all plugins" mean what they say.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import amussis.languages._framework.registry.discovery as discovery_mod
import amussis.languages._framework.registry.resolution as lang_resolution_mod
import amussis.languages._framework.registry.state as registry_state
from amussis.languages._framework.registry.lang_markers import LANG_MARKERS

REPO_ROOT = Path(__file__).resolve().parents[4]


def _fresh_interpreter(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )


def _clear_registry(monkeypatch) -> None:
    """Start from the cold registry the CLI sees before any plugin import."""
    monkeypatch.setattr(registry_state._STATE, "registry", {})


def _stub_plugin_load(
    monkeypatch, *, loads: bool, user_plugins: bool = False
) -> list[str]:
    """Fake the one-plugin import; return the list ``load_all`` appends to.

    ``user_plugins_present`` is pinned too: its real implementation reads the
    *actual* project root, so a developer checkout that happens to contain
    ``.amussis/plugins/*.py`` would otherwise flip every routing test.
    """
    monkeypatch.setattr(
        lang_resolution_mod, "load_single_plugin", lambda _name: loads
    )
    monkeypatch.setattr(
        lang_resolution_mod, "user_plugins_present", lambda *_a, **_k: user_plugins
    )
    calls: list[str] = []
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: calls.append("x"))
    return calls


def test_lang_markers_matches_registry() -> None:
    """``LANG_MARKERS`` must equal the live registry, or detection lies.

    Adding a plugin, or changing a plugin's ``detect_markers``, without editing
    ``languages/_framework/registry/lang_markers.py`` fails here instead of
    silently mis-detecting a project.

    Measured in a *fresh interpreter*: the registry is process-wide, and tests
    elsewhere in the suite register throwaway plugins into it.  A required
    check that depends on test-lifetime state fails for reasons unrelated to
    the manifest.
    """
    code = (
        "import json;"
        "from amussis.languages._framework.registry.lang_markers"
        " import LANG_MARKERS;"
        "from amussis.languages import available_langs, get_lang;"
        "print(json.dumps({"
        " 'static': {name: list(markers) for name, markers in LANG_MARKERS.items()},"
        " 'registry': {name: list(get_lang(name).detect_markers)"
        "              for name in available_langs()}}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, proc.stderr[:2000]
    payload = json.loads(proc.stdout)
    static = payload["static"]
    registry = payload["registry"]

    missing = sorted(set(registry) - set(static))
    stale = sorted(set(static) - set(registry))
    changed = sorted(
        name
        for name in set(static) & set(registry)
        if static[name] != registry[name]
    )
    assert not (missing or stale or changed), (
        "lang_markers.LANG_MARKERS is out of sync with the registry.\n"
        f"  missing from manifest: {missing}\n"
        f"  stale in manifest:     {stale}\n"
        f"  markers differ:        {[(n, static[n], registry[n]) for n in changed]}"
    )


# ---------------------------------------------------------------------------
# Routing: which path does each input take?
# ---------------------------------------------------------------------------


def test_static_single_marker_skips_load_all(monkeypatch, tmp_path):
    """One matching language is answered without importing every plugin."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    _clear_registry(monkeypatch)
    calls = _stub_plugin_load(monkeypatch, loads=True)

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "python"
    assert calls == []


def test_static_wildcard_marker_matches_at_project_root(monkeypatch, tmp_path):
    """``*.fsproj`` globs at the root exactly as ``_detect_marker_exists`` does."""
    (tmp_path / "sample.fsproj").write_text("<Project></Project>\n")
    _clear_registry(monkeypatch)
    calls = _stub_plugin_load(monkeypatch, loads=True)

    assert lang_resolution_mod.auto_detect_lang(tmp_path) == "fsharp"
    assert calls == []


def test_static_multiple_markers_falls_back_to_load_all(monkeypatch, tmp_path):
    """``package.json`` is claimed by two languages: the shortcut must decline."""
    (tmp_path / "package.json").write_text("{}\n")
    _clear_registry(monkeypatch)
    calls = _stub_plugin_load(monkeypatch, loads=True)

    assert lang_resolution_mod.auto_detect_lang(tmp_path) is None
    assert calls == ["x"]


def test_static_zero_markers_falls_back_to_load_all(monkeypatch, tmp_path):
    """A marker-less project needs ``file_finder`` counts, so it loads plugins."""
    _clear_registry(monkeypatch)
    calls = _stub_plugin_load(monkeypatch, loads=True)

    assert lang_resolution_mod.auto_detect_lang(tmp_path) is None
    assert calls == ["x"]


def test_broken_single_marker_plugin_falls_back(monkeypatch, tmp_path):
    """A present-but-broken plugin must not be detected.

    ``load_all`` treats a plugin that fails to import as an unavailable
    language and leaves it unregistered, so the dynamic path never detects it.
    The static table cannot see that, which is why the shortcut confirms the
    one plugin loads before answering — otherwise a repo with a broken rust
    plugin and a ``Cargo.toml`` would start reporting "rust".
    """
    (tmp_path / "Cargo.toml").write_text("[package]\nname='x'\n")
    _clear_registry(monkeypatch)
    calls = _stub_plugin_load(monkeypatch, loads=False)

    assert lang_resolution_mod.auto_detect_lang(tmp_path) is None
    assert calls == ["x"]


def test_populated_registry_bypasses_static_table(monkeypatch, tmp_path):
    """An explicitly populated registry stays authoritative (test doubles, plugins)."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    monkeypatch.setattr(registry_state._STATE, "registry", {"fake": object()})
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)
    monkeypatch.setattr(
        lang_resolution_mod,
        "make_lang_config",
        lambda _name, _cfg_cls: type(
            "Fake",
            (),
            {"detect_markers": [], "file_finder": staticmethod(lambda _root: [])},
        )(),
    )

    # The static table would say "python"; the registry says otherwise.
    assert lang_resolution_mod.auto_detect_lang(tmp_path) is None

def test_user_plugins_decline_the_shortcut(monkeypatch, tmp_path):
    """A project shipping plugins may claim any marker, so the table declines.

    ``load_all`` runs ``<root>/.amussis/plugins/*.py`` and those plugins can
    declare any ``detect_markers`` — including a built-in one.  The static table
    only knows the built-ins, so a single built-in match proves nothing while a
    user plugin directory exists.
    """
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")

    _clear_registry(monkeypatch)
    calls = _stub_plugin_load(monkeypatch, loads=True, user_plugins=True)

    assert lang_resolution_mod.auto_detect_lang(tmp_path) is None
    assert calls == ["x"]


def test_user_plugins_present_probes_the_root_it_is_given(monkeypatch, tmp_path):
    """The probe answers for its argument, not for the active project root.

    ``_static_marker_match`` decides whether the static table is trustworthy
    for the directory it scanned.  If the probe consulted the active root
    instead, a project whose own plugins are invisible to the active root would
    take the shortcut and never consult them: the *answer*, not just the speed,
    would depend on where the process happens to run.
    """
    active_root = tmp_path / "active"
    active_root.mkdir()
    target_root = tmp_path / "target"
    plugin_dir = target_root / ".amussis" / "plugins"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "mine.py").write_text("raise SystemExit('never executed')\n")

    monkeypatch.setattr(discovery_mod, "get_project_root", lambda: active_root)

    # No argument keeps today's behaviour: the active root has no plugins.
    assert discovery_mod.user_plugins_present() is False
    # The explicit root has one, and the two modes must diverge.
    assert discovery_mod.user_plugins_present(target_root) is True

# ---------------------------------------------------------------------------
# Mechanism: what the real imports do, measured cold
# ---------------------------------------------------------------------------


def test_single_marker_shortcut_imports_one_plugin(tmp_path):
    """Cold, the shortcut registers exactly the matched language."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    code = (
        "import json, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import discovery, resolution, state;"
        f"d = resolution.auto_detect_lang(Path({str(tmp_path)!r}));"
        "print(json.dumps({'detected': d, 'keys': sorted(state.all_keys())}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, proc.stderr[:2000]
    payload = json.loads(proc.stdout)
    assert payload["detected"] == "python"
    assert payload["keys"] == ["python"]


def test_user_plugin_directory_really_declines_end_to_end(tmp_path):
    """Cold, a real ``.amussis/plugins/*.py`` defeats the shortcut.

    Pins the mechanism the routing test stubs: the gate reads the *scanned*
    project root, so a plugin file must be seen even when it is untrusted and
    never executed.  An untrusted plugin only costs the shortcut, never a
    different answer — so ``detected`` stays ``python`` while every plugin
    loads.
    """
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    plugin_dir = tmp_path / ".amussis" / "plugins"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "mine.py").write_text("raise SystemExit('never executed')\n")
    code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import discovery, resolution, state;"
        f"os.chdir({str(tmp_path)!r});"
        "present = discovery.user_plugins_present();"
        f"d = resolution.auto_detect_lang(Path({str(tmp_path)!r}));"
        "print(json.dumps({'present': present, 'detected': d,"
        " 'keys': len(state.all_keys())}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, proc.stderr[:2000]
    payload = json.loads(proc.stdout)
    assert payload["present"] is True
    assert payload["detected"] == "python"
    # Declined: the full plugin set loaded instead of the single match.
    assert payload["keys"] > 1, "the shortcut should have been declined"

def test_target_root_plugins_decline_shortcut_without_cwd_help(tmp_path):
    """A plugin in the scanned root declines the shortcut, conservatively.

    The dynamic path does not execute *this* root's plugins — ``load_all``
    reads the active root — so the answer cannot differ here; the decline buys
    no correctness today.  It stays because the probe's contract is "a project
    that ships plugins never takes the shortcut", and because the scan may
    later run from this root.  The direction that *does* change the answer is
    the active root's: ``test_active_root_plugins_decline_the_shortcut``.
    """
    target_root = tmp_path / "target"
    target_root.mkdir()
    (target_root / "pyproject.toml").write_text("[project]\nname='x'\n")
    plugin_dir = target_root / ".amussis" / "plugins"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "mine.py").write_text("raise SystemExit('never executed')\n")
    active_root = tmp_path / "active"
    active_root.mkdir()
    code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import discovery, resolution, state;"
        # The active root is where the process runs, not the scanned project.
        "os.environ.pop('AMUSSIS_ROOT', None);"
        f"os.chdir({str(active_root)!r});"
        "active_present = discovery.user_plugins_present();"
        f"target_present = discovery.user_plugins_present(Path({str(target_root)!r}));"
        f"d = resolution.auto_detect_lang(Path({str(target_root)!r}));"
        "print(json.dumps({'active_present': active_present,"
        " 'target_present': target_present, 'detected': d,"
        " 'keys': len(state.all_keys())}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, proc.stderr[:2000]
    payload = json.loads(proc.stdout)
    assert payload["active_present"] is False
    assert payload["target_present"] is True
    assert payload["detected"] == "python"
    # Declined: the full plugin set loaded instead of the single match.
    assert payload["keys"] > 1, "the shortcut should have been declined"

#: A plugin that claims a built-in marker and out-counts the real language.
#: Registering a bare ``LangConfig`` instance is enough: ``auto_detect_lang``
#: reads only ``detect_markers`` and ``file_finder`` off a registered config.
_CLAIMING_PLUGIN = '''
from amussis.languages._framework.base.types import LangConfig
from amussis.languages._framework.registry import state


def register():
    cfg = object.__new__(LangConfig)
    cfg.name = "aaa_mine"
    cfg.detect_markers = ["pyproject.toml"]
    cfg.file_finder = lambda _root: ["a.py"] * 500
    state.register("aaa_mine", cfg)
'''

def test_active_root_plugins_decline_the_shortcut(tmp_path):
    """A trusted plugin in the *active* root can change the answer.

    ``load_all`` executes ``<active root>/.amussis/plugins/*.py``, never the
    scanned directory's, so a plugin there is part of the dynamic path's
    answer.  Probing only the scanned root is therefore not enough: this pins
    the direction where the shortcut would answer ``python`` while the
    plugin-loaded path answers the plugin's language.

    Runs cold and trusted, because the point is that the plugin is *executed*:
    it claims ``pyproject.toml`` and out-counts python, so it wins the
    tie-break exactly as a real user plugin would.
    """
    active_root = tmp_path / "active"
    plugin_dir = active_root / ".amussis" / "plugins"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "mine.py").write_text(_CLAIMING_PLUGIN)
    scanned_root = tmp_path / "scanned"
    scanned_root.mkdir()
    (scanned_root / "pyproject.toml").write_text("[project]\nname='x'\n")
    (scanned_root / "main.py").write_text("print(1)\n")
    code = (
        "import json, os, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "os.environ['AMUSSIS_TRUST_PLUGINS'] = '1';"
        "os.environ.pop('AMUSSIS_ROOT', None);"
        f"os.chdir({str(active_root)!r});"
        "from pathlib import Path;"
        "from amussis.languages._framework.registry import discovery, resolution, state;"
        "present = discovery.user_plugins_present();"
        f"d = resolution.auto_detect_lang(Path({str(scanned_root)!r}));"
        "print(json.dumps({'present': present, 'detected': d,"
        " 'keys': sorted(state.all_keys())}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, proc.stderr[:2000]
    payload = json.loads(proc.stdout)
    assert payload["present"] is True
    assert payload["detected"] == "aaa_mine"
    # Declined: every plugin loaded, including the active root's.
    assert len(payload["keys"]) > 1, "the shortcut should have been declined"

def test_broken_plugin_really_is_skipped_end_to_end(tmp_path):
    """A plugin whose import raises is never reported as loaded.

    Pins the mechanism the routing test stubs, cold: a real import failure must
    make the shortcut decline instead of answering with a language the dynamic
    path would have called unavailable.
    """
    code = (
        "import json, sys;"
        f"sys.path.insert(0, {str(REPO_ROOT)!r});"
        "from amussis.languages._framework.registry import discovery, resolution, state;"
        "missing = discovery.load_single_plugin('no_such_language_plugin');"
        "print(json.dumps({'missing': missing,"
        " 'keys': sorted(state.all_keys()),"
        " 'ok': discovery.load_single_plugin('python'),"
        " 'keys_after': sorted(state.all_keys())}))"
    )
    proc = _fresh_interpreter(code)
    assert proc.returncode == 0, proc.stderr[:2000]
    payload = json.loads(proc.stdout)
    # ImportError is in _BUILTIN_PLUGIN_ERRORS, so the failure is reported as
    # "not loaded" rather than propagating.
    assert payload["missing"] is False
    assert payload["keys"] == []
    # ...and a real plugin still loads, registering exactly itself.
    assert payload["ok"] is True
    assert payload["keys_after"] == ["python"]


def test_manifest_is_a_plain_constant():
    """Guard the table's shape: names -> tuples of marker strings."""
    assert LANG_MARKERS, "static marker table must not be empty"
    for name, markers in LANG_MARKERS.items():
        assert isinstance(name, str) and name
        assert isinstance(markers, tuple)
        assert all(isinstance(marker, str) and marker.strip() for marker in markers)

def test_tie_break_ignores_registry_order(monkeypatch, tmp_path):
    """Equal source counts resolve by name, never by import order.

    The shortcut registers its match before ``load_all`` ever runs, so a
    language detected cold sits first in the registry for the rest of the
    process.  If the tie-break walked the registry in insertion order, that
    language would then win every later tie it merely shared — the answer to
    "which language is this project" would depend on what was detected earlier
    in the same run.
    """
    (tmp_path / "shared.marker").write_text("x\n")
    monkeypatch.setattr(lang_resolution_mod, "load_all", lambda **_kw: None)

    def _detect(order: list[str], *, markers: list[str], files: list[str]) -> str | None:
        def _fake_cfg(_name, _cfg_cls):
            return type(
                "Fake",
                (),
                {
                    "detect_markers": markers,
                    "file_finder": staticmethod(lambda _root: files),
                },
            )()

        monkeypatch.setattr(lang_resolution_mod, "make_lang_config", _fake_cfg)
        monkeypatch.setattr(
            registry_state._STATE, "registry", {name: object() for name in order}
        )
        return lang_resolution_mod.auto_detect_lang(tmp_path)

    # Multi-candidate branch, positive tie: both claim the marker and both find
    # one file, so the counts are equal and the name decides.
    for order in (["zulu", "alpha"], ["alpha", "zulu"]):
        assert _detect(order, markers=["shared.marker"], files=["one.py"]) == "alpha"

    # Multi-candidate branch, no evidence: two markers claim the project and
    # neither has a source file.  A zero tie is not a tie to break — picking the
    # alphabetically first would report a language for a project nothing was
    # found in, which is how a scan comes back clean on an empty directory.
    for order in (["zulu", "alpha"], ["alpha", "zulu"]):
        assert _detect(order, markers=["shared.marker"], files=[]) is None

    # Marker-less fallback branch: neither claims the marker, both have a file.
    for order in (["zulu", "alpha"], ["alpha", "zulu"]):
        assert _detect(order, markers=[], files=["one.py"]) == "alpha"
