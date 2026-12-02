"""Centralized optional dependency availability checks."""

from __future__ import annotations

from importlib.util import find_spec


TREESITTER_EXTRAS_HINT = (
    'pip install "amussis[treesitter] @ '
    'git+https://github.com/limbonggg/Amussis.git"'
)


def has_module(module_name: str) -> bool:
    """Return True when a Python module can be imported in this environment."""
    name = str(module_name or "").strip()
    if not name:
        return False
    return find_spec(name) is not None


__all__ = ["TREESITTER_EXTRAS_HINT", "has_module"]

