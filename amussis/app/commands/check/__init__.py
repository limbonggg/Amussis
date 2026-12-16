"""Check command package with a stable package-root entrypoint."""

from __future__ import annotations

import argparse


def cmd_check(args: argparse.Namespace) -> None:
    """Dispatch to the check command implementation."""
    from .cmd import cmd_check as _cmd_check

    _cmd_check(args)


__all__ = ["cmd_check"]
