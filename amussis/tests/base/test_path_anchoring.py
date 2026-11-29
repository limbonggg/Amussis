"""rel() vs rel_to_project(): CWD-anchored vs project-root-anchored paths.

``rel()`` keeps CWD semantics because the CLI feeds it user-supplied paths
(``--path``, ``move`` arguments). Discovery keys are already stated relative to
the project root, so they must be normalized with ``rel_to_project()`` instead;
anchoring them at the CWD makes them escape the project.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.base.discovery.file_paths import rel, rel_to_project


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Project root, a directory inside it, and a CWD outside it."""
    root = tmp_path / "root"
    inside = root / "pkg"
    elsewhere = tmp_path / "elsewhere"
    inside.mkdir(parents=True)
    elsewhere.mkdir()
    (inside / "mod.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    return root, inside, elsewhere


def test_rel_to_project_ignores_cwd(tree, monkeypatch: pytest.MonkeyPatch):
    root, _inside, elsewhere = tree
    monkeypatch.chdir(elsewhere)
    assert rel_to_project("pkg/mod.py") == "pkg/mod.py"
    # Same key from inside the project must give the same answer.
    monkeypatch.chdir(root)
    assert rel_to_project("pkg/mod.py") == "pkg/mod.py"


def test_rel_to_project_absolute_and_relative_spellings_agree(
    tree, monkeypatch: pytest.MonkeyPatch
):
    root, _inside, elsewhere = tree
    absolute = str(root / "pkg" / "mod.py")
    monkeypatch.chdir(elsewhere)
    from_relative = rel_to_project("pkg/mod.py")
    from_absolute = rel_to_project(absolute)
    assert from_relative == from_absolute == "pkg/mod.py"
    # Idempotent: re-normalizing the normalized value changes nothing.
    assert rel_to_project(from_relative) == from_relative


def test_rel_to_project_outside_root_falls_back(tree, tmp_path: Path):
    outside = str(tmp_path / "other" / "mod.py")
    normalized = rel_to_project(outside)
    assert not Path(normalized).is_absolute()
    assert normalized.startswith("..")
    # Escaping relative input falls back the same way instead of raising.
    assert rel_to_project("../outside/mod.py") == "../outside/mod.py"


def test_rel_to_project_keeps_codebase_wide_sentinel(tree):
    assert rel_to_project("") == "."
    assert rel_to_project(".") == "."


def test_rel_resolves_user_supplied_path_against_cwd(tree, monkeypatch: pytest.MonkeyPatch):
    """The behaviour rel() must keep: a relative --path means "from my CWD"."""
    _root, inside, _elsewhere = tree
    monkeypatch.chdir(inside)
    # User stands in <root>/pkg and types `--path mod.py`.
    assert rel("mod.py") == "pkg/mod.py"
    # ... and `--path ../pkg` from the same place.
    assert rel("../pkg/mod.py") == "pkg/mod.py"


def test_user_supplied_path_differs_between_the_two_helpers(
    tree, monkeypatch: pytest.MonkeyPatch
):
    """Proof the split is deliberate: same input, different anchoring."""
    _root, inside, _elsewhere = tree
    monkeypatch.chdir(inside)
    # CWD-anchored: <root>/pkg/mod.py -> "pkg/mod.py".
    assert rel("mod.py") == "pkg/mod.py"
    # Root-anchored: <root>/mod.py (the discovery-key reading).
    assert rel_to_project("mod.py") == "mod.py"
