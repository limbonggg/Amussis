"""Reset hooks for runtime registries.

The language framework (L2) may not import the scoring policy registry (L4),
so each higher-layer registry registers its own reset here and the framework
calls one downward-only boundary.
"""

from __future__ import annotations

from collections.abc import Callable

_RESET_HOOKS: list[Callable[[], None]] = []


def register_reset_hook(hook: Callable[[], None]) -> None:
    """Register a callable that restores one registry to its built-in defaults."""
    _RESET_HOOKS.append(hook)


def run_reset_hooks() -> None:
    """Run every registered reset hook in registration order."""
    for hook in tuple(_RESET_HOOKS):
        hook()


__all__ = ["register_reset_hook", "run_reset_hooks"]
