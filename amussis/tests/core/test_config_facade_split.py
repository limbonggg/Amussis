"""Facade contract for the ``amussis.base.config`` split.

The package ``__init__`` is a pure facade: every public name must be the
identical object its defining sibling exports, so callers, monkeypatch
seams, and the hermetic sandbox all rebind one object instead of drifting
copies. Structural pins, not behavior — behavior is pinned by
``test_config.py`` and ``test_operator_scope.py``.
"""

from __future__ import annotations

import importlib

import amussis.base.config as config_facade

_EXPECTED_HOMES: dict[str, tuple[str, ...]] = {
    "amussis.base.config.paths": ("_default_config_file",),
    "amussis.base.config.settings": (
        "add_exclude_pattern",
        "add_ignore_pattern",
        "save_config",
        "set_config_value",
        "set_ignore_metadata",
        "unset_config_value",
    ),
    "amussis.base.config.load": (
        "_ignore_operator_scope_keys",
        "_load_config_payload",
        "_migrate_from_state_files",
        "clear_corrupt_config_warning_cache_for_tests",
        "clear_operator_scope_warning_cache_for_tests",
        "config_for_query",
        "load_config",
    ),
    "amussis.base.config.scope_migration": ("migrate_operator_scope",),
}


def test_every_split_name_is_the_sibling_object() -> None:
    for module_name, names in _EXPECTED_HOMES.items():
        module = importlib.import_module(module_name)
        for name in names:
            assert getattr(config_facade, name) is getattr(module, name), (
                f"facade {name} is not the {module_name} object"
            )


def test_facade_all_covers_the_split_names() -> None:
    exported = set(config_facade.__all__)
    for names in _EXPECTED_HOMES.values():
        for name in names:
            if name.startswith("_"):
                continue
            assert name in exported, f"{name} missing from facade __all__"


def test_facade_modules_stay_under_the_size_budget() -> None:
    """The split exists because the facade carried implementation."""
    from pathlib import Path

    config_dir = Path(config_facade.__file__).parent
    init_lines = (config_dir / "__init__.py").read_text(encoding="utf-8").splitlines()
    assert len(init_lines) <= 200, (
        f"facade grew implementation again: {len(init_lines)} lines"
    )
    for module_name in ("paths", "settings", "load", "scope_migration"):
        lines = (config_dir / f"{module_name}.py").read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 500, f"{module_name}.py exceeds 500 lines: {len(lines)}"
