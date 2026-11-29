"""Exclusion normalization for the ruff-backed Python detectors.

Ruff reports ABSOLUTE paths. The exclusion grammar (``matches_exclusion``) is
project-relative, so handing the raw tool spelling to the matcher made
dir-glob exclusions such as ``billing/*`` silently dead: the excluded finding
was re-emitted on every scan and its state record stayed ``open`` with a fresh
``last_seen``. These pins cover the detector-level behavior, the population
(denominator) the unused detector is scored against, and the matcher contract
that forces the normalization to live in the caller.
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.discovery.file_paths import matches_exclusion
from amussis.base.discovery.source import set_exclusions
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python.detectors import unused as unused_mod
from amussis.languages.python.detectors.ruff_smells import detect_with_ruff_smells
from amussis.languages.python.detectors.unused import detect_unused
from amussis.languages.python.phases import phase_unused

# The detector falls back to ``python -m ruff`` when no ``ruff`` binary is on
# PATH, so gate on the detector's real capability -- not on ``which`` alone.
# Gating on ``which`` skipped the whole unused suite on a venv that can run it.
_RUFF_AVAILABLE = (
    shutil.which("ruff") is not None or importlib.util.find_spec("ruff") is not None
)
pytestmark = pytest.mark.skipif(not _RUFF_AVAILABLE, reason="ruff not installed")


def _py(project: Path, relative: str, code: str) -> Path:
    target = project / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(code)
    return target


def _unused_project(project: Path) -> Path:
    """A tree where every file has an unused import."""
    _py(project, "app.py", "import sys\n\nprint('app')\n")
    _py(project, "core.py", "import sys\n\nprint('core')\n")
    _py(project, "billing/core.py", "import os\n\nprint('billing')\n")
    return project


def _files(entries: list[dict]) -> list[str]:
    return [str(Path(entry["file"])) for entry in entries]


# ── Matcher contract: the caller must normalize absolute tool output ──────


def test_absolute_tool_path_cannot_match_a_dir_glob(tmp_path: Path) -> None:
    """``billing/*`` matches the project-relative spelling and nothing else.

    This is why the detector must relativize before matching: loosening the
    matcher to accept the absolute spelling (e.g. substring matching) would
    violate the documented grammar for all ten of its callers.
    """
    absolute = str(tmp_path / "billing" / "core.py")

    assert matches_exclusion("billing/core.py", "billing/*") is True
    assert matches_exclusion(absolute, "billing/*") is False


# ── unused detector: entries ──────────────────────────────────────────────


def test_dir_glob_exclusion_drops_absolute_ruff_findings(tmp_path: Path) -> None:
    """A ``billing/*`` exclusion hides *absolute* ruff findings under billing.

    Before the fix the raw absolute path was passed to ``matches_exclusion``,
    which only matches project-relative paths, so ``billing/core.py`` was
    re-reported as unused on every scan.
    """
    project = _unused_project(tmp_path)
    billing = project / "billing"

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions(["billing/*"])
        entries, total = detect_unused(project, category="imports")

    files = _files(entries)
    assert all(not Path(file).is_relative_to(billing) for file in files), files
    assert any(Path(file).name == "app.py" for file in files), files
    assert total == 2  # app.py + core.py; billing/core.py left scan scope


def test_exact_name_exclusion_still_matches_at_any_depth(tmp_path: Path) -> None:
    """A name pattern keeps working after normalization (no regression).

    ``core.py`` is a name pattern: it matches both root ``core.py`` and
    ``billing/core.py`` at any depth, even though the tool reported them as
    absolute paths.
    """
    project = _unused_project(tmp_path)

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions(["core.py"])
        entries, _ = detect_unused(project, category="imports")

    assert [Path(file).name for file in _files(entries)] == ["app.py"]


def test_nested_scan_path_anchors_exclusions_at_project_root(tmp_path: Path) -> None:
    """The grammar is project-relative; a nested scan must not rebase it.

    Scanning ``<project>/src`` while exclusions read ``src/billing/*`` has to
    match, because discovery matches the same project-relative spelling. A
    filter that relativized against the *scan root* would produce
    ``billing/core.py`` and leak the finding.
    """
    project = tmp_path
    _py(project, "src/app.py", "import sys\n\nprint('app')\n")
    _py(project, "src/billing/core.py", "import os\n\nprint('billing')\n")

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions(["src/billing/*"])
        entries, total = detect_unused(project / "src", category="imports")

    assert [Path(file).name for file in _files(entries)] == ["app.py"]
    assert total == 1


def test_relative_scan_path_still_matches_dir_glob(tmp_path: Path) -> None:
    """``--path .`` keeps exclusions: the filter anchors at the project root.

    Ruff reports absolute paths even when the target is ``.``, so the filter
    must not receive the possibly-relative scan path as its run path:
    ``Path(raw).relative_to(Path("."))`` raises and ``drop_excluded_entries``
    keeps the entry. The absolute ``get_project_root()`` anchor removes the
    no-op; measured ruff spelling is absolute for both ``.`` and an absolute
    target.
    """
    project = _unused_project(tmp_path)

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions(["billing/*"])
        entries, total = detect_unused(Path("."), category="imports")

    assert sorted(Path(file).name for file in _files(entries)) == ["app.py", "core.py"]
    assert total == 2


def test_exclusion_filter_also_applies_to_pyflakes_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Normalization lives after *either* linter, not inside the ruff parser.

    Stubs stand at the linter seam; the assertion is on the retained entry set,
    so a filter that only handled ruff output fails here.
    """
    project = _unused_project(tmp_path)
    billing_entry = {
        "file": str(project / "billing" / "core.py"),
        "line": 1,
        "col": 0,
        "name": "os",
        "category": "imports",
    }
    app_entry = {
        "file": str(project / "app.py"),
        "line": 1,
        "col": 0,
        "name": "sys",
        "category": "imports",
    }
    monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
    monkeypatch.setattr(
        unused_mod, "_try_pyflakes", lambda path, category: [billing_entry, app_entry]
    )

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions(["billing/*"])
        entries, _ = detect_unused(project, category="imports")

    assert entries == [app_entry]


# ── unused detector: the scored population (denominator) ──────────────────


def test_unused_potential_is_the_discovery_population(tmp_path: Path) -> None:
    """An excluded file must not inflate the population ``unused`` is scored on.

    Measured shape: 3 ``.py`` files, one excluded -> 3 without the exclusion
    and 2 with it, both for the detector's ``total_files`` and for the
    ``potentials['unused']`` the phase returns into state. Deriving this from
    the tool's own walk (which reports the excluded file) would leave it at 3
    and reweight a correct finding set.
    """
    project = _unused_project(tmp_path)
    lang = SimpleNamespace(zone_map=None)

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions([])
        _, unexcluded_total = detect_unused(project, category="imports")
        _, unexcluded_potentials = phase_unused(project, lang)
        set_exclusions(["billing/*"])
        _, excluded_total = detect_unused(project, category="imports")
        _, excluded_potentials = phase_unused(project, lang)

    assert unexcluded_total == 3
    assert excluded_total == 2
    assert unexcluded_potentials == {"unused": 3}
    assert excluded_potentials == {"unused": 2}


# ── ruff smells detector: entries ─────────────────────────────────────────


def _smell_matches(entries: list[dict], smell_id: str) -> list[str]:
    for entry in entries:
        if entry["id"] == smell_id:
            return [str(match["file"]) for match in entry["matches"]]
    return []


def test_ruff_smells_drops_dir_glob_excluded_absolute_paths(
    tmp_path: Path,
) -> None:
    """``billing/*`` hides the ruff-smell findings reported under billing.

    Same absolute-path defect as ``unused``: E722 inside the excluded tree was
    buggy the same way and must not be re-emitted.
    """
    project = tmp_path
    _py(project, "app.py", "x = 1\nif x == None:\n    pass\n")
    _py(project, "billing/core.py", "try:\n    x = 1\nexcept:\n    pass\n")
    billing = project / "billing"

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions(["billing/*"])
        entries = detect_with_ruff_smells(project)

    assert entries is not None
    assert _smell_matches(entries, "none_comparison"), entries
    assert _smell_matches(entries, "bare_except") == []
    for entry in entries:
        for match in entry["matches"]:
            assert not Path(match["file"]).is_relative_to(billing), entry


def test_ruff_smells_nested_scan_anchors_exclusions_at_project_root(
    tmp_path: Path,
) -> None:
    """A nested scan keeps the project-relative exclusion spelling."""
    project = tmp_path
    _py(project, "src/app.py", "x = 1\nif x == None:\n    pass\n")
    _py(project, "src/billing/core.py", "try:\n    x = 1\nexcept:\n    pass\n")

    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions(["src/billing/*"])
        entries = detect_with_ruff_smells(project / "src")

    assert entries is not None
    assert _smell_matches(entries, "none_comparison"), entries
    assert _smell_matches(entries, "bare_except") == []
