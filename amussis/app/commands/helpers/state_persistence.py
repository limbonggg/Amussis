"""State/config persistence boundaries for command handlers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from amussis.base import config as config_mod
from amussis.base.exception_sets import CommandError, LockTimeoutError
from amussis.state_io import mutate_state
from amussis.state_io import StateModel

T = TypeVar("T")

def mutate_state_or_exit(
    fn: Callable[[StateModel], T],
    state_file: Path | None,
    *,
    rotate_backup: bool = True,
    preview_loader: Callable[[Path], StateModel] | None = None,
) -> T:
    """Run a locked read-modify-write on state with a consistent CLI boundary."""
    try:
        return mutate_state(
            fn,
            state_file,
            rotate_backup=rotate_backup,
            preview_loader=preview_loader,
        )
    except LockTimeoutError:
        # Contention is exit 3 (blocked), never the generic failure this
        # wrapper otherwise reports: ``LockTimeoutError`` is an ``OSError``
        # by design, so it must be named before the broad catch below
        # .
        raise
    except OSError as exc:
        raise CommandError(f"could not save state: {exc}") from exc

def save_config_or_exit(config: dict) -> None:
    """Persist config with a consistent CLI error boundary."""
    try:
        config_mod.save_config(config)
    except LockTimeoutError:
        raise
    except OSError as exc:
        raise CommandError(f"could not save config: {exc}") from exc

__all__ = [
    "mutate_state_or_exit",
    "save_config_or_exit",
]
