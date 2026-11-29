"""Behavioural coverage for high-priority modules and their import edges.

The import-edge tests used to grep module source for forbidden import strings,
which fails on a harmless comment edit and passes when the module imports the
same thing through an alias. They now import the subject in a clean interpreter
and assert what actually landed in ``sys.modules``.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess  # nosec B404
import sys
from pathlib import Path

import amussis.app.commands.helpers.display as display_mod
import amussis.app.commands.next as next_pkg
import amussis.app.commands.status as status_pkg
import amussis.intelligence.review.importing.parse as review_import_parse_mod
import amussis.languages.typescript.fixers.import_rewrite as ts_import_rewrite_mod
import amussis.languages.typescript.fixers.syntax_scan as ts_syntax_scan_mod

REPO_ROOT = Path(__file__).resolve().parents[3]

# ---------------------------------------------------------------------------
# Behaviour
# ---------------------------------------------------------------------------

def test_direct_coverage_priority_modules_behavior():
    assert display_mod.short_issue_id("foo::bar::baz").startswith("foo")
    assert ts_syntax_scan_mod.collapse_blank_lines(["a", "", "", "b"]) == ["a", "", "b"]
    rewritten, removed = ts_import_rewrite_mod.remove_symbols_from_import_stmt(
        "import { A, B } from 'pkg';\n",
        {"A"},
    )
    assert rewritten is not None
    assert "B" in rewritten
    assert removed == {"A"}

def test_review_import_parse_normalizes_legacy_findings_alias():
    payload, errors = review_import_parse_mod._normalize_import_root_payload(
        {"findings": []}
    )
    assert errors == []
    assert payload == {"issues": []}

# ---------------------------------------------------------------------------
# Import edges — asserted on a real interpreter, not on source text
# ---------------------------------------------------------------------------

def _modules_after(import_statements: str) -> set[str]:
    """Import *import_statements* in a clean interpreter; return ``sys.modules``.

    A fresh process is the only way to answer "does importing X also import Y"
    without depending on what the rest of the session already imported, and
    without reading the source text.
    """
    script = (
        "import json, sys\n"
        f"{import_statements}\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    completed = subprocess.run(  # nosec B603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )
    return set(json.loads(completed.stdout))

def test_engine_layer_imports_without_the_app_layer():
    """The engine layer must be importable on its own.

    This replaces three source-text greps that named modules which no longer
    exist (`triage_playbook`, `scorecard_parts.dimensions`, `engine.plan`), so
    they could never fail. The property they were reaching for is real and
    falsifiable: importing these engine modules must not drag in `amussis.app`.

    The direction is also enforced by the architecture ratchet
    (`test_runtime_upward_edge_ratchet`); this pins it at the import level, where
    a new app import inside an engine module shows up immediately.
    """
    imported = _modules_after(
        "import amussis.engine._work_queue.synthetic\n"
        "import amussis.engine.planning.dimension_rows"
    )

    app_modules = sorted(name for name in imported if name.startswith("amussis.app"))
    assert app_modules == [], f"engine import pulled in the app layer: {app_modules}"

def test_the_removed_plan_queue_facade_is_gone():
    """`amussis.engine.plan_queue` was deleted; resurrecting it must fail here.

    Unlike the checks above this one is falsifiable by construction: re-adding
    the module file makes `find_spec` return a spec.
    """
    assert importlib.util.find_spec("amussis.engine.plan_queue") is None

# ---------------------------------------------------------------------------
# Package-level contracts, asserted on the module objects
# ---------------------------------------------------------------------------

def test_next_and_status_packages_do_not_re_export_through_getattr():
    """Both packages are thin stubs; a lazy `__getattr__` would hide that."""
    assert not hasattr(next_pkg, "__getattr__")
    assert not hasattr(status_pkg, "__getattr__")

def test_importing_language_packages_does_not_mutate_the_registry():
    """A language package must register its hooks, not add itself to the registry.

    Import-time `register_lang(...)` calls make the set of available languages
    depend on import order, which is how `amussis langs` starts lying.

    Both probes run in a fresh interpreter. `available_langs()` is unusable as
    the probe because it calls `load_all()`, which imports every language
    package itself -- the "before" snapshot would already contain the packages
    under test. The raw registry state is read instead, and a clean process is
    required because sibling test modules call `load_all()` at import time and
    no fixture resets the registry between tests.
    """
    script = (
        "import json\n"
        "from amussis.languages._framework.registry import state\n"
        "before = state.all_keys()\n"
        "import amussis.languages.csharp\n"
        "import amussis.languages.dart\n"
        "import amussis.languages.gdscript\n"
        "import amussis.languages.go\n"
        "import amussis.languages.python\n"
        "import amussis.languages.typescript\n"
        "print(json.dumps({'before': before, 'after': state.all_keys()}))\n"
    )
    completed = subprocess.run(  # nosec B603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )

    observed = json.loads(completed.stdout)
    assert observed["before"] == []
    assert observed["after"] == []
