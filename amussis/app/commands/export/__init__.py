"""Export command package with a stable package-root entrypoint."""

from __future__ import annotations

import argparse


def cmd_export(args: argparse.Namespace) -> None:
    """Dispatch to the export command implementation."""
    from .cmd import cmd_export as _cmd_export

    _cmd_export(args)


__all__ = ["cmd_export"]
