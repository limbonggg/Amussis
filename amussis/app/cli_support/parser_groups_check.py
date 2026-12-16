"""Parser group for the read-only ``check`` certification gate command."""

from __future__ import annotations

import argparse

from amussis.app.cli_support.output_options import add_output_options


def add_policy_option(parser: argparse.ArgumentParser) -> None:
    """Register the one-shot certification policy override flag."""
    parser.add_argument(
        "--policy",
        type=str,
        default=None,
        metavar="certified|mechanical-only",
        help=(
            "One-shot certification policy override (invalid values are a "
            "usage error, exit 2)"
        ),
    )


def _add_check_parser(sub: argparse._SubParsersAction) -> None:
    p_check = sub.add_parser(
        "check",
        help="Evaluate the certification gate (read-only; exit 0 pass, 3 unmet)",
    )
    p_check.add_argument("--state", type=str, default=None, help="Path to state file")
    add_output_options(p_check, formats=("terminal", "json"))
    add_policy_option(p_check)


__all__ = ["_add_check_parser", "add_policy_option"]
