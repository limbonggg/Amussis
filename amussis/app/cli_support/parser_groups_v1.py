"""Subcommand parser registrations for gate, trend, and state commands."""

from __future__ import annotations

import argparse
from typing import Any

from amussis.app.cli_support.arg_types import positive_int
from amussis.app.cli_support.output_options import add_output_options


def _state_flag_parent(*, suppress: bool) -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--state",
        type=str,
        default=argparse.SUPPRESS if suppress else None,
        help="Path to state file",
    )
    return parent


def register_v1_parsers(sub: Any) -> None:
    """Register the ``gate``, ``trend``, and ``state`` CLI subcommands."""
    p_gate = sub.add_parser(
        "gate",
        help="Evaluate a policy-as-code quality gate against current project state",
        description=(
            "Reads state read-only and never repairs it: an unreadable state "
            "document refuses with exit 3 instead of being judged."
        ),
        epilog="""\
examples:
  amussis gate --min-strict 85 --max-t1 0
  amussis gate --policy .amussis/gate.json --json
  amussis gate --state .amussis/state-python.json --format json""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_gate.add_argument("--state", type=str, default=None, help="Path to state file")
    p_gate.add_argument(
        "--policy",
        type=str,
        default=None,
        help="Path to a JSON gate policy file (must be passed explicitly; .amussis/gate.json is never auto-loaded)",
    )
    p_gate.add_argument(
        "--min-strict",
        type=float,
        default=None,
        help="Minimum required strict score (0-100)",
    )
    p_gate.add_argument(
        "--min-objective",
        type=float,
        default=None,
        help="Minimum required objective score (0-100)",
    )
    p_gate.add_argument(
        "--max-t1",
        type=int,
        default=None,
        help="Maximum allowed open Tier 1 (critical) issues",
    )
    p_gate.add_argument(
        "--max-open",
        type=int,
        default=None,
        help="Maximum allowed total open issues",
    )
    p_gate.add_argument(
        "--max-coverage-warnings",
        type=int,
        default=None,
        help="Maximum allowed detector coverage warnings",
    )
    add_output_options(p_gate, formats=("terminal", "json"))

    p_trend = sub.add_parser(
        "trend",
        help="Show historical score trends, velocity, and regression analytics",
        epilog="""\
examples:
  amussis trend
  amussis trend --window 20 --json
  amussis trend --state .amussis/state-python.json --format json""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_trend.add_argument("--state", type=str, default=None, help="Path to state file")
    p_trend.add_argument(
        "--window",
        type=positive_int,
        default=10,
        help="Number of recent scans to include (default: 10)",
    )
    add_output_options(p_trend, formats=("terminal", "json"))

    state_parent = _state_flag_parent(suppress=False)
    state_sub_parent = _state_flag_parent(suppress=True)

    p_state = sub.add_parser(
        "state",
        help="Manage state storage backend (migrate JSON <-> SQLite WAL, stats, verify)",
        parents=[state_parent],
        epilog="""\
examples:
  amussis state stats --json
  amussis state migrate --to sqlite
  amussis state verify --state .amussis/state-python.json""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    state_sub = p_state.add_subparsers(dest="state_action", required=True)

    p_migrate = state_sub.add_parser(
        "migrate",
        help="Migrate project state between JSON and SQLite WAL (state.db)",
        parents=[state_sub_parent],
    )
    p_migrate.add_argument(
        "--to",
        required=True,
        choices=("sqlite", "json"),
        help="Target state backend format",
    )
    p_migrate.add_argument(
        "--compact",
        action="store_true",
        help="Write compact (no-whitespace) JSON when migrating to json",
    )
    p_migrate.add_argument(
        "--force",
        action="store_true",
        help="Replace a divergent target after backing it up to <name>.bak",
    )

    p_stats = state_sub.add_parser(
        "stats",
        help="Display active state backend, file sizes, and record counts",
        parents=[state_sub_parent],
    )
    add_output_options(p_stats, formats=("terminal", "json"))

    p_verify = state_sub.add_parser(
        "verify",
        help="Verify state lossless round-trip and SQLite PRAGMA integrity_check",
        parents=[state_sub_parent],
    )
    p_verify.add_argument(
        "--compare-json",
        action="store_true",
        help="Also verify state.db matches state.json when SQLite is active",
    )


__all__ = ["register_v1_parsers"]
