"""Centralized optional dependency availability checks."""

from __future__ import annotations

from importlib.util import find_spec


# The install hint for the tree-sitter extras. It lives here because this module
# is a leaf (it imports only ``importlib.util``), so every layer that needs to
# name the extras can share one string. The previous home,
# ``generic_support.capabilities``, could not be imported from
# ``languages/_framework/base`` or ``languages/_framework/treesitter`` without
# closing a runtime cycle, so both of those carried hand-copied duplicates.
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

