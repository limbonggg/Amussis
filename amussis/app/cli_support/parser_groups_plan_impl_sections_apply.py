"""Apply/schema parser section builders for plan command."""

from __future__ import annotations

import argparse


def _add_apply_subparser(plan_sub) -> None:
    p_apply = plan_sub.add_parser(
        "apply",
        help="Apply a bulk plan-organization payload (see `plan schema`)",
        epilog="""\
examples:
  amussis plan schema > schema.json        # inspect the payload contract
  amussis plan apply payload.json --dry-run  # preview; persists nothing
  amussis plan apply payload.json          # materialize atomically""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_apply.add_argument(
        "payload_file",
        metavar="PAYLOAD_FILE",
        help="Path to the JSON apply payload (contract: `amussis plan schema`)",
    )
    p_apply.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help=(
            "Validate and preview the materialization on a loaded copy; "
            "persist nothing and emit the would-apply summary"
        ),
    )
    # SUPPRESS copy of the parent flag, the repair-state precedent: written
    # after the verb it wins, written before it the parent's value survives.
    p_apply.add_argument(
        "--state", type=str, default=argparse.SUPPRESS, help="Path to state file",
    )


def _add_schema_subparser(plan_sub) -> None:
    plan_sub.add_parser(
        "schema",
        help="Print the `plan apply` payload schema as JSON",
    )


__all__ = ["_add_apply_subparser", "_add_schema_subparser"]
