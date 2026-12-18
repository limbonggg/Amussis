"""CLI handlers for ``amussis review --trust-dimensions`` / ``--untrust-dimensions``."""

from __future__ import annotations

from pathlib import Path

from amussis.app.commands.helpers.operator_config import (
    translate_operator_config_error,
)
from amussis.base.config.dimension_trust import (
    pin_dimension_overlay,
    unpin_dimension_overlay,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError, LockTimeoutError, UsageError
from amussis.base.output.terminal import colorize

__all__ = ["do_trust_dimensions", "do_untrust_dimensions"]


def do_trust_dimensions(file_path: str) -> None:
    """Pin a project-local custom dimensions overlay by SHA-256 in operator config."""
    project_root = get_project_root()
    try:
        with translate_operator_config_error():
            digest = pin_dimension_overlay(Path(file_path), project_root)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    except LockTimeoutError:
        raise
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc

    raw = Path(file_path).expanduser()
    resolved = (raw if raw.is_absolute() else project_root / raw).resolve()
    print(colorize(f"  Pinned custom dimensions overlay: {resolved}", "green"))
    print(colorize(f"  sha256: {digest}", "dim"))
    print(
        colorize(
            "  If this file changes, it will be skipped until you re-pin it "
            "with `amussis review --trust-dimensions`.",
            "dim",
        )
    )


def do_untrust_dimensions(file_path: str) -> None:
    """Remove an operator-side SHA-256 pin for a project-local dimensions overlay."""
    project_root = get_project_root()
    try:
        with translate_operator_config_error():
            removed = unpin_dimension_overlay(Path(file_path), project_root)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    except LockTimeoutError:
        raise
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc

    raw = Path(file_path).expanduser()
    resolved = (raw if raw.is_absolute() else project_root / raw).resolve()
    if removed:
        print(colorize(f"  Revoked dimensions overlay pin: {resolved}", "green"))
        return
    print(colorize(f"  No dimensions overlay pin found for {resolved}", "yellow"))
