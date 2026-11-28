"""CLI parser construction helpers."""

from __future__ import annotations

import argparse
import platform
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as get_version

from amussis.app.cli_support.parser_groups import (
    _add_backlog_parser,
    _add_config_parser,
    _add_detect_parser,
    _add_directives_parser,
    _add_dev_parser,
    _add_exclude_parser,
    _add_autofix_parser,
    _add_langs_parser,
    _add_move_parser,
    _add_next_parser,
    _add_plugins_parser,
    _add_review_parser,
    _add_scan_parser,
    _add_setup_parser,
    _add_show_parser,
    _add_status_parser,
    _add_suppress_parser,
    _add_tree_parser,
    _add_update_skill_parser,
    _add_viz_parser,
    _add_zone_parser,
    _lang_option_help,
)
from amussis.app.cli_support.parser_groups_plan_impl import add_plan_parser

USAGE_EXAMPLES = """
workflow:
  scan       Run detectors, update state, show diff
  status     Score dashboard with dimension health
  next       Show the next execution item from the living plan
  backlog    Show broader backlog items not currently in execution
  plan       Living plan: prioritize, cluster, resolve, skip, annotate

investigate:
  show       Dig into issues by file/dir/detector/ID
  tree       Annotated codebase tree (zoom with --focus)
  viz        Interactive HTML treemap
  detect     Run a single detector directly (bypass state)

improve:
  autofix    Auto-fix mechanical issues
  suppress   Suppress issues matching a pattern
  exclude    Exclude path pattern from scanning
  move       Move file/dir and update import references
  review     Holistic subjective review (LLM-based)

configure:
  zone       Show/set zone classifications
  config     Project configuration
  plugins    Inspect/manage which plugin files may execute
  directives View/set agent directives for phase transitions
  langs      List language plugins
  dev        Developer utilities
  setup         Install bundled global AI skill files
  update-skill  Install/update agent skill document

examples:
  amussis scan
  amussis scan --skip-slow --profile ci
  amussis plan                        # prioritized markdown plan
  amussis plan queue                  # compact table of execution items
  amussis next --count 10             # top 10 execution items
  amussis backlog --count 10          # top 10 backlog items
  amussis show src/components/Modal.tsx
  amussis plan resolve "unused::src/foo.tsx::React" \\
    --note "removed import" --attest "I have actually ..."
  amussis review --run-batches --parallel --scan-after-import
"""


class _NoAbbrevArgumentParser(argparse.ArgumentParser):
    """Argparse parser variant that disables long-option abbreviation."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def cli_version_string() -> str:
    """Return the best available CLI version label.

    Public so ``cli.main`` can answer ``--version`` without building the parser
    (PLAN-B §3.3).
    """
    try:
        version_label = f"amussis {get_version('amussis')}"
    except PackageNotFoundError:
        version_label = "amussis (version unknown)"
    return f"{version_label}\nPython {platform.python_version()} at {sys.executable}"


def create_parser(*, langs: list[str], detector_names: list[str]) -> argparse.ArgumentParser:
    """Build top-level CLI parser with all subcommands."""

    parser = _NoAbbrevArgumentParser(
        prog="amussis",
        description="Amussis — codebase health tracker",
        epilog=USAGE_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--lang",
        type=str,
        default=None,
        help=_lang_option_help(langs),
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=None,
        metavar="PATTERN",
        help="Path pattern to exclude (component/prefix match; repeatable)",
    )
    parser.add_argument(
        "--version",
        "-V",
        action="version",
        version=cli_version_string(),
    )
    parser.add_argument(
        "--log-level",
        choices=("debug", "info", "warning", "error"),
        default=None,
        metavar="LEVEL",
        help=(
            "Diagnostic verbosity on stderr: debug, info, warning (default), "
            "error. Overrides AMUSSIS_LOG_LEVEL."
        ),
    )
    parser.add_argument(
        "--trust-plugins",
        action="store_true",
        default=False,
        help=(
            "Load plugin files from ./.amussis/plugins/ for this run. "
            "This is an operator decision: it is never read from the scanned "
            "repository's config file."
        ),
    )
    sub = parser.add_subparsers(
        dest="command",
        parser_class=_NoAbbrevArgumentParser,
    )
    # workflow
    _add_scan_parser(sub, langs)
    _add_status_parser(sub)
    _add_next_parser(sub)
    _add_backlog_parser(sub)
    add_plan_parser(sub)
    # investigate
    _add_show_parser(sub)
    _add_tree_parser(sub)
    _add_viz_parser(sub)
    _add_detect_parser(sub, detector_names)
    # improve
    _add_autofix_parser(sub, langs)
    _add_suppress_parser(sub)
    _add_exclude_parser(sub)
    _add_move_parser(sub)
    _add_review_parser(sub)
    # configure
    _add_zone_parser(sub)
    _add_config_parser(sub)
    _add_plugins_parser(sub)
    _add_directives_parser(sub)
    _add_langs_parser(sub)
    _add_dev_parser(sub)
    _add_setup_parser(sub)
    _add_update_skill_parser(sub)
    return parser


__all__ = ["USAGE_EXAMPLES", "cli_version_string", "create_parser"]
