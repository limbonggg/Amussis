"""Packaging metadata invariants for optional dependency extras."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path


def _optional_dependencies() -> dict[str, list[str]]:
    pyproject_path = Path(__file__).resolve().parents[3] / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data.get("project", {})
    optional = project.get("optional-dependencies", {})
    assert isinstance(optional, dict), "project.optional-dependencies must be a table"
    return optional


def _package_names(specs: list[str]) -> set[str]:
    names: set[str] = set()
    for spec in specs:
        name = re.split(r"[<>=!~;\s\[]", str(spec), maxsplit=1)[0].strip().lower()
        if name:
            names.add(name)
    return names


def test_full_extra_matches_union_of_other_extras() -> None:
    optional = _optional_dependencies()
    full_specs = optional.get("full")
    assert isinstance(full_specs, list), "optional extra 'full' must be a list"

    other_extra_names = [name for name in optional if name != "full"]
    expected = sorted(
        {
            str(spec)
            for extra_name in other_extra_names
            for spec in optional.get(extra_name, [])
        }
    )
    actual = sorted(str(spec) for spec in full_specs)
    assert actual == expected


def test_treesitter_extra_declares_runtime_and_language_pack() -> None:
    optional = _optional_dependencies()
    treesitter_specs = optional.get("treesitter")
    assert isinstance(treesitter_specs, list), "optional extra 'treesitter' must be a list"
    package_names = _package_names(treesitter_specs)
    assert "tree-sitter" in package_names
    assert "tree-sitter-language-pack" in package_names


def test_treesitter_language_pack_is_pinned_to_the_verified_major_line() -> None:
    """The pack spec must stay inside the verified host-native 1.x line.

    History: the 1.0 rewrite (Rust-native bindings) broke API compatibility,
    which is why the spec was capped ``<1.0``.  The modern 1.x line changed
    course to host-native passthrough -- verified empirically against 1.29.0:
    ``get_language``/``get_parser`` return genuine ``tree_sitter`` types,
    ``Query``/``QueryCursor`` interop works, and every grammar this project
    uses loads offline.  The floor sits at the verified version and the cap
    keeps the same protection against the next major rewrite.
    """
    optional = _optional_dependencies()
    treesitter_specs = optional.get("treesitter")
    assert isinstance(treesitter_specs, list), "optional extra 'treesitter' must be a list"

    language_pack_specs = [
        str(spec)
        for spec in treesitter_specs
        if str(spec).startswith("tree-sitter-language-pack")
    ]

    assert language_pack_specs == ["tree-sitter-language-pack>=1.29,<2.0"]


def test_tree_sitter_runtime_is_capped_in_both_extras() -> None:
    """The host ``tree-sitter`` runtime stays inside the verified range.

    The language pack passes host-native bindings through, so an
    unverified future host release must not be admitted silently by
    either extra that declares it.
    """
    optional = _optional_dependencies()
    for extra_name in ("treesitter", "full"):
        specs = optional.get(extra_name)
        assert isinstance(specs, list), f"optional extra {extra_name!r} must be a list"
        runtime_specs = [
            str(spec) for spec in specs if str(spec).startswith("tree-sitter>")
        ]
        assert runtime_specs == ["tree-sitter>=0.25,<0.28"], extra_name
