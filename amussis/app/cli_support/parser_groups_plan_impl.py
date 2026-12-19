"""CLI parser group builder for plan command family."""

from __future__ import annotations

import argparse

from .parser_groups_plan_impl_sections_annotations import (
    _add_annotation_subparsers,
    _add_resolve_subparser,
    _add_skip_subparsers,
)
from .parser_groups_plan_impl_sections_apply import (
    _add_apply_subparser,
    _add_schema_subparser,
)
from .parser_groups_plan_impl_sections_cluster import _add_cluster_subparser
from .parser_groups_plan_impl_sections_queue_reorder import (
    _add_promote_subparser,
    _add_queue_subparser,
    _add_reorder_subparser,
)
from .parser_groups_plan_impl_sections_triage_commit_scan import (
    _add_commit_log_subparser,
    _add_policy_subparser,
    _add_repair_state_subparser,
    _add_scan_gate_subparser,
    _add_triage_subparser,
)


_PLAN_OUTPUT_SUBCOMMANDS = ("queue", "show", "schema")
_PLAN_OUTPUT_NESTED_SUBCOMMANDS = (("cluster", "export"),)

_PLAN_STATE_HELP = "Path to state file"

_PLAN_TRAILING_OUTPUT_HELP = (
    "Write the report to FILE instead of stdout (refuses to overwrite "
    "existing files). Same flag as `amussis plan --output FILE "
    "<subcommand>`; either spelling works."
)


def _nested_subparser_choices(parser: argparse.ArgumentParser) -> dict:
    """The subcommand parsers *parser* registered through ``add_subparsers``."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _iter_plan_subparsers(
    plan_sub: argparse._SubParsersAction,
) -> list[argparse.ArgumentParser]:
    """Every subparser registered below the ``plan`` parser, depth first."""
    parsers: list[argparse.ArgumentParser] = []
    for parser in plan_sub.choices.values():
        parsers.append(parser)
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                parsers.extend(_iter_plan_subparsers(action))
    return parsers


def _wire_trailing_state_flag(plan_sub: argparse._SubParsersAction) -> None:
    """Let every plan action accept ``--state`` after the verb.

    ``--state`` is declared on the parent ``plan`` parser, so
    ``amussis plan --state FILE <action>`` works. argparse never lets a
    subparser consume its parent's option, so the trailing spelling
    ``amussis plan <action> --state FILE`` died at
    ``error: unrecognized arguments: --state FILE`` (exit 2). Each copy uses
    ``default=argparse.SUPPRESS``: written after the verb the copy fills in
    ``args.state``, written before it the parent's value survives untouched.
    One flag, one meaning, whichever position it is written in.
    """
    for parser in _iter_plan_subparsers(plan_sub):
        parser.add_argument(
            "--state", type=str, default=argparse.SUPPRESS,
            help=_PLAN_STATE_HELP,
        )


def _wire_trailing_output_flag(plan_sub: argparse._SubParsersAction) -> None:
    """Let the document subcommands accept ``--output`` after the verb.

    ``--output`` is declared on the parent ``plan`` parser, so
    ``amussis plan --output FILE queue`` works: the dispatch in ``plan.cmd``
    captures the report and writes the artifact. But argparse never lets a
    subparser consume its parent's option, so the spelling the help names —
    ``amussis plan queue --output FILE`` — died at
    ``error: unrecognized arguments: --output FILE`` (exit 2) before that
    dispatch ever ran. All three documented sub-command spellings were
    unreachable; only ``plan --output FILE`` (no subcommand) worked.

    Each copy uses ``default=argparse.SUPPRESS``, the convention the trailing
    ``--state`` copies use: written after the verb the copy fills in
    ``args.output``, written before it the parent's value survives untouched.
    One flag, one meaning, whichever position it is written in.
    """
    targets = [plan_sub.choices.get(name) for name in _PLAN_OUTPUT_SUBCOMMANDS]
    for path in _PLAN_OUTPUT_NESTED_SUBCOMMANDS:
        parser = plan_sub.choices.get(path[0])
        if parser is not None:
            parser = _nested_subparser_choices(parser).get(path[1])
        targets.append(parser)
    for parser in targets:
        if parser is None:
            continue
        parser.add_argument(
            "--output", type=str, metavar="FILE",
            default=argparse.SUPPRESS, help=_PLAN_TRAILING_OUTPUT_HELP,
        )


def add_plan_parser(sub) -> None:
    p_plan = sub.add_parser(
        "plan",
        help="Living plan: generate, show, resolve, skip, cluster, triage",
        description="""\
Manage the living plan — a persistent layer on top of the work queue.
Track custom ordering, clusters, skips, and per-issue annotations.
Run with no subcommand to generate a prioritized markdown plan (execution
queue plus backlog, per the queue's selection rules).""",
        epilog="""\
typical workflow:
  amussis scan                       # detect issues
  amussis plan                       # prioritized markdown plan
  amussis plan queue                 # compact table of execution items
  amussis plan cluster create ...    # group related issues
  amussis plan focus <cluster>       # narrow scope
  amussis next                       # work on the next item
  amussis plan resolve <id> --note "Resolved after applying the reviewed fix" --confirm  # mark as fixed

patterns (used by reorder, skip, resolve, describe, note, etc.):
  Patterns match issues by detector, file, ID prefix, glob, or name.
  Cluster names also work as patterns — they expand to all member IDs.
  Examples: "security", "src/foo.py", "unused::*React*", "my-cluster"

subcommands:
  show       Show plan metadata summary
  queue      Compact table of execution queue items
  reset      Reset plan to empty
  promote    Promote backlog issues or clusters into the queue
  reorder    Reposition issues or clusters in the queue
  resolve    Mark issues as fixed (score movement + next-step)
  describe   Set augmented description
  note       Set note on issues
  skip       Skip issues (temporary/permanent/false_positive)
  unskip     Bring skipped issues back to queue
  protect    Hold review items out of automated triage (user-owned exclusion)
  unprotect  Release held review items back to automated triage
  backlog    Move deferred items to backlog (remove from plan)
  reopen     Reopen resolved issues
  focus      Set or clear active cluster focus
  cluster    Manage issue clusters
  triage     Staged triage workflow (after review)
  scan-gate  Check or skip scan requirement for workflow items
  commit-log Track commits and resolved issues for PR updates
  policy     Manage project policy rules (enforced during triage and review)
  repair-state Rebuild state.json from surviving plan metadata
  apply      Apply a bulk plan-organization payload (see `plan schema`)
  schema     Print the `plan apply` payload schema as JSON""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_plan.add_argument("--state", type=str, default=None, help=_PLAN_STATE_HELP)
    p_plan.add_argument(
        "--output", type=str, metavar="FILE",
        help=(
            "Write the report to file instead of stdout (refuses to overwrite "
            "existing files). Supported by: plan (no subcommand), plan queue, "
            "plan show, plan schema, plan cluster export NAME — for the "
            "subcommand forms "
            "the flag may be written before or after the subcommand. Every "
            "other plan subcommand refuses this flag."
        ),
    )

    plan_sub = p_plan.add_subparsers(dest="plan_action")

    plan_sub.add_parser("show", help="Show plan metadata summary")

    _add_queue_subparser(plan_sub)

    plan_sub.add_parser("reset", help="Reset plan to empty")

    _add_promote_subparser(plan_sub)
    _add_reorder_subparser(plan_sub)
    _add_annotation_subparsers(plan_sub)
    _add_skip_subparsers(plan_sub)
    _add_resolve_subparser(plan_sub)
    _add_cluster_subparser(plan_sub)
    _add_triage_subparser(plan_sub)
    _add_scan_gate_subparser(plan_sub)
    _add_commit_log_subparser(plan_sub)
    _add_policy_subparser(plan_sub)
    _add_repair_state_subparser(plan_sub)
    _add_apply_subparser(plan_sub)
    _add_schema_subparser(plan_sub)

    _wire_trailing_state_flag(plan_sub)
    _wire_trailing_output_flag(plan_sub)


__all__ = ["add_plan_parser"]
