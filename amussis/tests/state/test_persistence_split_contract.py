"""Contract for the persistence structural split.

The facade ``amussis.engine._state.persistence`` keeps every public name it
exported before the split. The security path predicates and the write helper
move to leaf modules, and the facade re-exports the same objects so callers
keep importing the facade unchanged. The load/save implementation stays in
the facade module: an implementation sibling that imports the state schema
would join the package's static import cycle, and the cycle budget may not
grow.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest

from amussis.engine._state import persistence

PUBLIC_NAMES = {
    "detector_cache_path",
    "is_addressable_state_path",
    "is_in_state_dir",
    "is_state_artifact_name",
    "load_detector_cache",
    "load_state",
    "mutate_state",
    "mutate_state_and_plan",
    "resolve_state_path",
    "save_detector_cache",
    "save_state",
    "state_dir_anchor",
}

PUBLIC_OWNERS = {
    "detector_cache_path": "persistence_paths",
    "is_addressable_state_path": "persistence_paths",
    "is_in_state_dir": "persistence_paths",
    "is_state_artifact_name": "persistence_paths",
    "resolve_state_path": "persistence_paths",
    "state_dir_anchor": "persistence_paths",
}

WRITE_DOORS = ("load_state", "mutate_state", "mutate_state_and_plan", "save_state")


def _sibling(name: str):
    return importlib.import_module(f"amussis.engine._state.{name}")


def test_facade_keeps_every_public_name_and_reexports_the_leaf_owners() -> None:
    assert set(persistence.__all__) == PUBLIC_NAMES
    for public_name, module_name in PUBLIC_OWNERS.items():
        owner = _sibling(module_name)
        assert getattr(persistence, public_name) is getattr(owner, public_name)


def test_public_write_doors_stay_in_the_facade_module() -> None:
    for name in WRITE_DOORS:
        assert (
            getattr(persistence, name).__module__
            == "amussis.engine._state.persistence"
        )


def test_write_path_helpers_live_in_their_leaf_module() -> None:
    io = _sibling("persistence_io")
    for name in ("_write_state_file", "_content_is_on_disk"):
        assert getattr(io, name).__module__ == "amussis.engine._state.persistence_io"
    # The rotation/reload seams stay where callers patch them: the facade.
    for name in ("_take_backup_once", "_atomic_backup", "_parses_as_state_document"):
        assert getattr(persistence, name).__module__ == "amussis.engine._state.persistence"


def test_state_artifact_names_are_only_the_names_the_tool_writes() -> None:
    paths = _sibling("persistence_paths")
    assert paths.is_state_artifact_name("state.json")
    assert paths.is_state_artifact_name("state-python.json")
    assert not paths.is_state_artifact_name("config.json")
    assert not paths.is_state_artifact_name("state-python.json.bak")
    assert not paths.is_state_artifact_name("not-state-python.json")


def test_addressable_state_path_requires_both_the_name_and_the_state_dir(
    tmp_path: Path,
) -> None:
    paths = _sibling("persistence_paths")
    addressable = tmp_path / ".amussis" / "state.json"
    outside = tmp_path / "state.json"

    # Existence is deliberately not required: a scan may create the file.
    assert paths.is_addressable_state_path(addressable)
    assert paths.state_dir_anchor(addressable) == tmp_path
    assert paths.is_in_state_dir(addressable)

    assert not paths.is_addressable_state_path(outside)
    assert paths.state_dir_anchor(outside) is None
    assert not paths.is_in_state_dir(outside)

    assert not paths.is_addressable_state_path(tmp_path / ".amussis" / "notes.txt")


def test_resolve_state_path_returns_the_spelling_of_a_missing_state_file(
    tmp_path: Path,
) -> None:
    paths = _sibling("persistence_paths")
    missing = tmp_path / ".amussis" / "state.json"
    assert paths.resolve_state_path(missing) == missing.resolve()


@pytest.mark.skipif(
    os.name != "posix",
    reason="creating symlinks needs a privilege Windows CI does not grant",
)
def test_addressable_path_judges_a_symlink_by_where_it_lands(tmp_path: Path) -> None:
    paths = _sibling("persistence_paths")
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    (state_dir / "config.json").write_text("{}", encoding="utf-8")
    link = state_dir / "state.json"
    link.symlink_to("config.json")

    assert paths.is_in_state_dir(link)
    assert not paths.is_addressable_state_path(link)
    assert paths.state_dir_anchor(link) is None
