"""The tree-sitter extras must be described by what *imports*, not what is findable.

Two defects share one contract:

* **A broken pack removed every language.** ``treesitter/__init__`` caught only
  ``ImportError`` around ``import tree_sitter_language_pack``. A native library
  that fails to load raises ``OSError``, which escaped the package import and
  aborted *every* plugin that reaches tree-sitter -- 30 of 31 languages on this
  checkout -- while discovery logged each casualty at DEBUG.
* **Two answers to one question.** Construction asked the package
  (``is_available``, a real import); reporting asked ``find_spec``. A pack that
  is findable but unimportable is exactly the case where they disagree, and the
  capability report then described an installed extra as absent, telling the
  user to install what they already have.

Both need the failure to happen at the *first* import of the pack, before
``treesitter`` caches its answer, so the probe runs in a clean subprocess: an
in-process reload cannot reproduce it faithfully. The pack is blocked at
``builtins.__import__`` rather than through ``sys.meta_path`` precisely because
``find_spec`` must keep finding it -- that disagreement is the bug.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

import amussis.languages._framework.registry.discovery as discovery_mod
import amussis.languages._framework.registry.state as registry_state

REPO_ROOT = Path(__file__).resolve().parents[4]

_PROBE = r'''
import builtins
import json
import logging
import sys

MODE = "__MODE__"
_real_import = builtins.__import__


class _GuardedImport:
    """Fail the pack import the way a broken/absent install would.

    Only ``__import__`` is intercepted: ``importlib.util.find_spec`` keeps
    answering "present", which is the state a half-installed native dependency
    leaves behind and the one the reporting path used to believe.

    ``healthy`` passes everything through, so the control run measures the same
    tree with a working pack: the language set it produces is the invariant the
    broken run must match.
    """

    def __call__(self, name, globals=None, locals=None, fromlist=(), level=0):
        if MODE != "healthy" and name.split(".")[0] == "tree_sitter_language_pack":
            if MODE == "absent":
                raise ModuleNotFoundError(
                    f"No module named {name!r}", name="tree_sitter_language_pack"
                )
            raise OSError("libtree_sitter.so: cannot open shared object file")
        return _real_import(name, globals, locals, fromlist, level)


builtins.__import__ = _GuardedImport()

records = []


class _Capture(logging.Handler):
    def emit(self, record):
        records.append([record.levelname, record.name, record.getMessage()])


logging.getLogger().addHandler(_Capture())
logging.getLogger().setLevel(logging.DEBUG)

from amussis.languages._framework.generic_support import capabilities
from amussis.languages._framework.generic_support.capabilities import (
    capability_report,
    treesitter_phase_contract,
)
from amussis.languages._framework.registry import state
from amussis.languages._framework.registry.discovery import load_all
from amussis.languages._framework.registry.resolution import get_lang
import amussis.languages._framework.treesitter as ts

load_all()
cfg = get_lang("go")
report = capability_report(cfg)
rust_report = capability_report(get_lang("rust"))

print("__RESULT__" + json.dumps({
    "is_available": ts.is_available(),
    "reporting_predicate": capabilities.has_tree_sitter_language_pack(),
    "load_errors": sorted(state.get_load_errors()),
    "keys": sorted(state.all_keys()),
    "go_loaded": cfg is not None,
    "go_has_ast_smells": any(p.label == "AST smells" for p in cfg.phases),
    "missing": report[1] if report is not None else None,
    "contract": {k: list(v) for k, v in treesitter_phase_contract().items()},
    "rust_missing": rust_report[1] if rust_report is not None else None,
    "warnings": [r for r in records if r[0] in ("WARNING", "ERROR")],
}))
'''


def _probe(mode: str) -> dict:
    """Run the probe in a clean interpreter with the pack import sabotaged.

    ``mode`` is ``healthy`` (control run, no sabotage), ``absent`` (the pack is
    not installed) or ``broken`` (it is findable but the import fails).
    """
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE.replace("__MODE__", mode)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=300,
        # Keep the parent's path: the probe must measure *this* environment,
        # including whatever makes the package importable in the first place.
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                p for p in (str(REPO_ROOT), os.environ.get("PYTHONPATH")) if p
            ),
        },
    )
    assert proc.returncode == 0, (
        f"probe mode={mode!r} exited {proc.returncode}\n"
        f"--- stderr ---\n{proc.stderr[-4000:]}\n"
        f"--- stdout ---\n{proc.stdout[-2000:]}"
    )
    payload = [
        line for line in proc.stdout.splitlines() if line.startswith("__RESULT__")
    ]
    assert payload, f"probe mode={mode!r} printed no result:\n{proc.stdout[-2000:]}"
    return json.loads(payload[-1][len("__RESULT__") :])


# ── L2: a broken pack degrades instead of deleting the languages ──────────


def test_broken_extras_keep_every_language_and_say_why():
    """``OSError`` from the native pack must not abort plugin discovery."""
    healthy = _probe("healthy")
    data = _probe("broken")

    assert data["go_loaded"] is True
    assert data["keys"] == healthy["keys"], (
        "a broken extra must not change which languages load"
    )
    assert data["load_errors"] == [], "no plugin should have failed to import"
    # Degraded, not pretending: the phases that need the pack are gone.
    assert data["go_has_ast_smells"] is False
    # Host-independent control: on an install without the extras the healthy run
    # also has no tree-sitter phases, so assert the coupling, not the value.
    assert healthy["go_has_ast_smells"] is healthy["is_available"], (
        "the probe cannot detect a change: a working pack must provide the phases"
    )

    reasons = [w[2] for w in data["warnings"] if "tree-sitter extras" in w[2]]
    assert reasons, f"the reason must be visible at WARNING: {data['warnings']}"
    assert any(
        "OSError" in reason and "cannot open shared object file" in reason
        for reason in reasons
    ), reasons


# ── L3: construction and reporting must give the same answer ──────────────


def test_predicate_matches_construction_on_this_host():
    """Whatever this host's install profile, both paths must agree."""
    from amussis.languages._framework.generic_support import capabilities
    from amussis.languages._framework.treesitter import is_available

    assert capabilities.has_tree_sitter_language_pack() == is_available()


def test_absent_extras_agree_and_name_the_install_hint():
    data = _probe("absent")

    assert data["is_available"] is False
    assert data["reporting_predicate"] is False, (
        "reporting must not claim the extras are present when they cannot import"
    )
    hint = data["missing"][-1] if data["missing"] else ""
    assert hint.startswith("tree-sitter extras"), data["missing"]
    assert "pip install" in hint


def test_a_plugin_that_cherry_picks_still_names_what_it_lost():
    """Rust derives its declaration from the spec registry, not from literals.

    The registry is empty until something publishes, and on a core install
    nothing reaches the publish through ``all_treesitter_phases`` (it returns []
    before ``get_spec``). A declaration captured empty drops the two phases rust
    actually loses from the report -- the quiet failure this contract exists to
    prevent.
    """
    data = _probe("absent")

    assert data["contract"].get("rust") == ["AST smells", "Responsibility cohesion"], (
        "a plugin's declared surface must resolve without the pack"
    )
    assert data["rust_missing"] is not None
    assert "AST smells" in data["rust_missing"], data["rust_missing"]
    assert "Responsibility cohesion" in data["rust_missing"], data["rust_missing"]


def test_broken_extras_agree_and_do_not_ask_for_a_reinstall_that_is_installed():
    data = _probe("broken")

    assert data["is_available"] is False
    assert data["reporting_predicate"] is False, (
        "a findable-but-unimportable pack is not an available one"
    )
    hint = data["missing"][-1] if data["missing"] else ""
    assert hint.startswith("tree-sitter extras"), data["missing"]
    # The old hint told the user to install something that was already there.
    assert "installed but unusable" in hint, hint
    assert "OSError" in hint, hint


def test_a_broken_install_is_degraded_exactly_like_an_absent_one():
    """Both unusable hosts lose the same phases; only the remedy differs.

    A broken pack must not be a second, quieter kind of degradation: the
    declaration still resolves (it is what says which phases went missing) and
    the report still names every one of them.
    """
    absent = _probe("absent")
    broken = _probe("broken")

    assert broken["contract"] == absent["contract"]
    assert broken["rust_missing"] is not None
    assert broken["rust_missing"][:-1] == absent["rust_missing"][:-1], (
        "only the trailing remedy differs between an absent and a broken pack"
    )
    assert "installed but unusable" in broken["rust_missing"][-1]
    assert "installed but unusable" not in absent["rust_missing"][-1]


# ── Discovery: the level must match the cause ─────────────────────────────


def _load_all_with_import_failure(monkeypatch, tmp_path, exc: BaseException) -> None:
    """Run ``load_all`` against a throwaway plugin dir whose one import fails."""
    (tmp_path / "plugin_broken.py").write_text("# placeholder\n")

    def fake_import_module(name, package=None):
        raise exc

    monkeypatch.setattr(importlib, "import_module", fake_import_module)
    monkeypatch.setattr(discovery_mod, "__file__", str(tmp_path / "discovery.py"))
    # ``load_all`` also scans the real project's ``.amussis/plugins``; on a
    # machine that has one, an untrusted-plugin WARNING would land in caplog and
    # make the "quiet" assertion below fail for a reason unrelated to the import
    # failure under test.
    monkeypatch.setattr(discovery_mod, "get_project_root", lambda: tmp_path)

    saved_registry = dict(registry_state.all_items())
    saved_attempted = registry_state.was_load_attempted()
    saved_errors = dict(registry_state.get_load_errors())
    try:
        registry_state.set_load_attempted(False)
        registry_state.set_load_errors({})
        discovery_mod.load_all()
    finally:
        for name, cfg in saved_registry.items():
            if not registry_state.is_registered(name):
                registry_state.register(name, cfg)
        registry_state.set_load_attempted(saved_attempted)
        registry_state.set_load_errors(saved_errors)


def test_discovery_warns_when_a_plugin_is_present_but_unimportable(
    monkeypatch, tmp_path, caplog
):
    """A broken plugin must be visible, with the reason, not DEBUG-only."""
    exc = OSError("libtree_sitter.so: cannot open shared object file")

    with caplog.at_level(
        logging.DEBUG, logger="amussis.languages._framework.registry.discovery"
    ):
        _load_all_with_import_failure(monkeypatch, tmp_path, exc)

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings, "a broken plugin import must be logged at WARNING"
    assert any(
        "cannot open shared object file" in r.getMessage()
        and "OSError" in r.getMessage()
        for r in warnings
    ), [r.getMessage() for r in warnings]


def test_discovery_keeps_a_genuinely_absent_optional_dependency_quiet(
    monkeypatch, tmp_path, caplog
):
    """An extra that is not installed is degraded, not broken: no WARNING."""
    exc = ModuleNotFoundError(
        "No module named 'amussis_absent_optional_extra'",
        name="amussis_absent_optional_extra",
    )

    with caplog.at_level(
        logging.DEBUG, logger="amussis.languages._framework.registry.discovery"
    ):
        _load_all_with_import_failure(monkeypatch, tmp_path, exc)

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        "amussis_absent_optional_extra" in r.getMessage() for r in caplog.records
    ), "the missing dependency must still be named at DEBUG"


@pytest.mark.parametrize("module", ["json", "amussis.base.optional_deps"])
def test_discovery_treats_a_missing_submodule_of_an_installed_package_as_broken(
    monkeypatch, tmp_path, caplog, module
):
    """``find_spec`` finding the package is the whole point: installed ≠ importable."""
    exc = ModuleNotFoundError(f"No module named {module!r}", name=module)

    with caplog.at_level(
        logging.DEBUG, logger="amussis.languages._framework.registry.discovery"
    ):
        _load_all_with_import_failure(monkeypatch, tmp_path, exc)

    assert [r for r in caplog.records if r.levelno == logging.WARNING]
