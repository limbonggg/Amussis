"""CLI handler for ``amussis review --init-key``."""

from __future__ import annotations

from amussis.app.commands.helpers.operator_config import (
    translate_operator_config_error,
)
from amussis.base.config import init_review_anchor_key
from amussis.base.exception_sets import CommandError, LockTimeoutError
from amussis.base.output.terminal import colorize

__all__ = ["do_init_key"]


def do_init_key(*, force: bool = False) -> None:
    """Initialize (or rotate with *force*) the operator review anchor key file."""
    try:
        with translate_operator_config_error():
            result = init_review_anchor_key(force=force)
    except LockTimeoutError:
        raise
    except OSError as exc:
        raise CommandError(
            f"could not initialize operator review anchor key: {exc}"
        ) from exc

    if result.repaired:
        print(
            colorize(
                f"  Tightened permissions on existing operator review anchor key: "
                f"{result.path} (mode 0600)",
                "green",
            )
        )
        print(
            colorize(
                "  Key material was left unchanged.",
                "dim",
            )
        )
        return

    if result.created:
        verb = "Regenerated" if result.overwritten else "Created"
        print(
            colorize(
                f"  {verb} operator review anchor key: {result.path} (mode 0600)",
                "green",
            )
        )
        print(
            colorize(
                "  `amussis review --prepare` and `--import` will use this key "
                "automatically unless AMUSSIS_REVIEW_ANCHOR_KEY is set.",
                "dim",
            )
        )
        return

    print(
        colorize(
            f"  Operator review anchor key already exists: {result.path}",
            "yellow",
        )
    )
    print(
        colorize(
            "  Left unchanged (pass --force to rotate; rotating invalidates "
            "HMACs on previously prepared packets).",
            "dim",
        )
    )
