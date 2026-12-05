"""Shared output-format options for command parsers."""

from __future__ import annotations

import argparse

__all__ = ["add_output_options", "normalize_output_options"]


def add_output_options(
    parser: argparse.ArgumentParser,
    *,
    formats: tuple[str, ...] = ("terminal", "json", "md"),
    default: str = "terminal",
) -> None:
    """Register ``--format`` and its ``--json`` alias on *parser*."""
    parser.add_argument(
        "--format",
        choices=formats,
        default=default,
        help=f"Output format (default: {default})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Alias for --format json",
    )


def normalize_output_options(args: argparse.Namespace) -> None:
    """Mirror ``--json`` and ``--format json`` onto each other."""
    if getattr(args, "json", False):
        args.format = "json"
    elif getattr(args, "format", "terminal") == "json":
        args.json = True
