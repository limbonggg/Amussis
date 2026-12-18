"""CLI parser subcommand group builders."""

from __future__ import annotations

import argparse

from amussis.app.cli_support.parser_groups_admin import (  # noqa: F401 (re-exports)
    _add_config_parser,
    _add_detect_parser,
    _add_dev_parser,
    _add_autofix_parser,
    _add_langs_parser,
    _add_move_parser,
    _add_plugins_parser,
    _add_review_parser,
    _add_viz_parser,
    _add_zone_parser,
)
from amussis.app.cli_support.arg_types import (
    non_negative_int,
    positive_int,
)
from amussis.app.cli_support.output_options import add_json_flag, add_output_options
from amussis.app.cli_support.parser_groups_plan_impl import add_plan_parser
from amussis.app.cli_support.target_path_help import SKILL_PATH_HELP, TARGET_PATH_HELP
from amussis.base.enums import issue_status_tokens
from amussis.base.tool_execution_policy import KNOWN_TOOL_CAPABILITIES
_STATUS_CHOICES = sorted(issue_status_tokens(include_all=True))

__all__ = [
    "_add_backlog_parser",
    "_add_export_parser",
    "_add_config_parser",
    "_add_detect_parser",
    "_add_dev_parser",
    "_add_exclude_parser",
    "_add_autofix_parser",
    "_add_suppress_parser",
    "_add_langs_parser",
    "_add_move_parser",
    "_add_next_parser",
    "_add_plugins_parser",
    "add_plan_parser",
    "_add_review_parser",
    "_add_scan_parser",
    "_add_show_parser",
    "_add_skill_parser",
    "_add_status_parser",
    "_add_tree_parser",
    "_add_viz_parser",
    "_add_zone_parser",
    "_lang_option_help",
]


def _lang_option_help(langs: list[str] | None) -> str:
    """Help text for ``--lang`` (global option and the scan subcommand copy).

    One builder for both copies: the scan subcommand accepts the flag in the
    position a reader of the global help would write it in, and two spellings
    of one option must not drift into two different descriptions.
    """
    lang_help = ", ".join(langs) if langs else "registered languages"
    return f"Language to scan ({lang_help}). Auto-detected if omitted."


def _add_scan_parser(sub, langs: list[str] | None = None) -> None:
    p_scan = sub.add_parser(
        "scan",
        help="Run all detectors, update state, show diff",
        epilog="""\
examples:
  amussis scan
  amussis scan --skip-slow
  amussis scan --profile ci
  amussis scan --lang python
  amussis scan --force-resolve""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_scan.add_argument(
        "--lang",
        type=str,
        default=argparse.SUPPRESS,
        help=_lang_option_help(langs),
    )
    p_scan.add_argument(
        "--path",
        type=str,
        default=None,
        help=(
            f"{TARGET_PATH_HELP}. Must be "
            "inside the project root; to scan another project, run from it or "
            "set AMUSSIS_ROOT"
        ),
    )
    p_scan.add_argument("--state", type=str, default=None, help="Path to state file")
    p_scan.add_argument("--changed-since", type=str, default=None, metavar="REF",
        help="Scope scan to files changed since Git ref (partial scan; preserves full-project denominators)",
    )
    p_scan.add_argument(
        "--by-language",
        action="store_true",
        help="Run independent scans for each detected language state",
    )
    p_scan.add_argument(
        "--reset-subjective",
        action="store_true",
        help="Reset subjective measures to 0 before running scan",
    )
    p_scan.add_argument(
        "--skip-slow", action="store_true", help="Skip slow detectors (dupes)"
    )
    p_scan.add_argument(
        "--profile",
        choices=["objective", "full", "ci"],
        default=None,
        help="Scan profile: objective, full, or ci",
    )
    p_scan.add_argument(
        "--force-resolve",
        action="store_true",
        help="Bypass suspect-detector protection for confirmed detectors only (detectors with reduced coverage or no run evidence stay protected)",
    )
    p_scan.add_argument(
        "--no-badge",
        action="store_true",
        help="Skip scorecard image generation (also: AMUSSIS_NO_BADGE=true)",
    )
    p_scan.add_argument(
        "--badge-path",
        type=str,
        default=None,
        metavar="PATH",
        help="Output path for scorecard image (default: scorecard.png)",
    )
    p_scan.add_argument(
        "--coverage-report", type=str, default=None, metavar="FILE",
        help="Path to LCOV (lcov.info) or Cobertura XML (coverage.xml) coverage report",
    )
    p_scan.add_argument(
        "--lang-opt",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="Language runtime option override (repeatable, e.g. --lang-opt roslyn_cmd='dotnet run ...')",
    )
    p_scan.add_argument(
        "--force-rescan",
        action="store_true",
        help="End the current cycle early and force the cycle boundary (requires --attest)",
    )
    p_scan.add_argument(
        "--attest",
        type=str,
        default=None,
        metavar="TEXT",
        help="Attestation for --force-rescan",
    )
    p_scan.add_argument(
        "--untrusted-project",
        action="store_true",
        default=argparse.SUPPRESS,
        help=(
            "Treat the scanned project as untrusted for this scan (global "
            "--untrusted-project copy): project-executing tools run only "
            "with a matching --allow-tool-execution capability."
        ),
    )
    p_scan.add_argument(
        "--allow-tool-execution",
        action="append",
        dest="allow_tool_execution_sub",
        default=argparse.SUPPRESS,
        choices=sorted(KNOWN_TOOL_CAPABILITIES),
        metavar="CAPABILITY",
        help="Allow one tool-execution capability (repeatable; global --allow-tool-execution copy)",
    )


def _add_status_parser(sub) -> None:
    p_status = sub.add_parser("status", help="Full project dashboard: score, dimensions, progress, coaching")
    p_status.add_argument("--state", type=str, default=None, help="Path to state file")
    add_output_options(p_status, formats=("terminal", "json"))
    p_status.add_argument(
        "--by-language",
        action="store_true",
        help="Show independent score rows for detected language states",
    )


def _add_tree_parser(sub) -> None:
    p_tree = sub.add_parser("tree", help="Annotated codebase tree (text)")
    p_tree.add_argument("--path", type=str, default=None, help=TARGET_PATH_HELP)
    p_tree.add_argument("--state", type=str, default=None, help="Path to state file")
    p_tree.add_argument(
        "--depth", type=positive_int, default=2, help="Max depth (default: 2)"
    )
    p_tree.add_argument(
        "--focus",
        type=str,
        default=None,
        help="Zoom into subdirectory (e.g. shared/components/MediaLightbox)",
    )
    p_tree.add_argument(
        "--min-loc", type=non_negative_int, default=0, help="Hide items below this LOC"
    )
    p_tree.add_argument(
        "--sort", choices=["loc", "issues", "coupling"], default="loc",
        help="Sort order (default: loc)",
    )
    p_tree.add_argument(
        "--detail", action="store_true", help="Show issue summaries per file"
    )


def _add_show_parser(sub) -> None:
    p_show = sub.add_parser(
        "show",
        help="Dig into issues by file, directory, detector, or ID",
        epilog="""\
examples:
  amussis show src/components/Modal.tsx
  amussis show unused --top 50
  amussis show --chronic
  amussis show '*' --status all

`show` is a read-only view. To record what you found use
`amussis plan note <id> "text"`, or attach the note to the decision itself:
`amussis plan resolve <id> --note "Resolved after applying the reviewed fix" --confirm` /
`amussis plan skip <id> --note "Accepted debt until the next refactor"`.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_show.add_argument(
        "pattern",
        nargs="?",
        default=None,
        help="File path, directory, detector name, issue ID, or glob",
    )
    p_show.add_argument("--state", type=str, default=None, help="Path to state file")
    p_show.add_argument(
        "--status",
        choices=_STATUS_CHOICES,
        default="open",
        help="Filter by status (default: open)",
    )
    p_show.add_argument(
        "--top", type=positive_int, default=20, help="Max files to show (default: 20)"
    )
    add_output_options(p_show, formats=("terminal", "json"))
    p_show.add_argument(
        "--output",
        type=str,
        metavar="FILE",
        help="Write JSON to file instead of terminal",
    )
    p_show.add_argument(
        "--chronic",
        action="store_true",
        help="Show issues that have been reopened 2+ times (chronic reopeners)",
    )
    p_show.add_argument(
        "--code", action="store_true", help="Show inline code snippets for each issue"
    )
    p_show.add_argument(
        "--no-budget",
        action="store_true",
        dest="no_budget",
        help="Bypass per-detector noise budget (show all matching issues)",
    )


def _add_next_parser(sub) -> None:
    p_next = sub.add_parser(
        "next",
        help="Show the next execution item from the living plan (read-only view)",
        epilog="""\
examples:
  amussis next                       # single highest-priority execution item
  amussis next --count 10            # top 10 execution items
  amussis next --group file          # group execution items by file
  amussis next --cluster my-cluster  # execution items in a plan cluster

Read-only: prints items without modifying the plan or state. `amussis plan queue`
is another read-only view (compact execution queue table); `amussis plan backlog`
mutates the plan by removing matching items from plan tracking.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_next.add_argument("--state", type=str, default=None, help="Path to state file")
    p_next.add_argument(
        "--count", type=positive_int, default=1, help="Number of items to show (default: 1)"
    )
    p_next.add_argument(
        "--scope",
        type=str,
        default=None,
        help="Optional scope filter (path, detector, ID prefix, or glob)",
    )
    p_next.add_argument(
        "--status",
        choices=_STATUS_CHOICES,
        default="open",
        help="Status filter for queue items (default: open)",
    )
    p_next.add_argument(
        "--group",
        choices=["item", "file", "detector"],
        default="item",
        help="Group output by item, file, or detector",
    )
    add_output_options(p_next)
    p_next.add_argument(
        "--explain",
        action="store_true",
        help="Show ranking rationale",
    )
    p_next.add_argument(
        "--cluster",
        type=str,
        default=None,
        metavar="NAME",
        help="Filter to a specific plan cluster",
    )
    p_next.add_argument(
        "--include-skipped",
        action="store_true",
        help="Include skipped items in the queue",
    )
    p_next.add_argument(
        "--output",
        type=str,
        metavar="FILE",
        help="Write to FILE instead of stdout: markdown with --format md, otherwise the JSON payload",
    )


def _add_backlog_parser(sub) -> None:
    p_backlog = sub.add_parser(
        "backlog",
        help="Show broader backlog items not currently driving execution (read-only view)",
        epilog="""\
examples:
  amussis backlog                    # top backlog item
  amussis backlog --count 20         # top 20 backlog items
  amussis backlog --group detector   # group by detector
  amussis backlog --scope security   # narrow backlog view

Read-only: prints backlog items without modifying the plan or state. Not to be
confused with `amussis plan backlog <pattern>`, which mutates the plan by moving
deferred items out of plan tracking. `amussis plan queue` is another read-only
view (compact execution queue table).""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_backlog.add_argument("--state", type=str, default=None, help="Path to state file")
    p_backlog.add_argument(
        "--count", type=positive_int, default=1, help="Number of items to show (default: 1)"
    )
    p_backlog.add_argument(
        "--scope",
        type=str,
        default=None,
        help="Optional scope filter (path, detector, ID prefix, or glob)",
    )
    p_backlog.add_argument(
        "--status",
        choices=_STATUS_CHOICES,
        default="open",
        help="Status filter for backlog items (default: open)",
    )
    p_backlog.add_argument(
        "--group",
        choices=["item", "file", "detector"],
        default="item",
        help="Group output by item, file, or detector",
    )
    add_output_options(p_backlog)
    p_backlog.add_argument(
        "--explain",
        action="store_true",
        help="Show ranking rationale",
    )
    p_backlog.add_argument(
        "--output",
        type=str,
        metavar="FILE",
        help="Write to FILE instead of stdout: markdown with --format md, otherwise the JSON payload",
    )


def _add_export_parser(sub) -> None:
    p_export = sub.add_parser(
        "export",
        help="Export open findings as SARIF 2.1.0 for code-scanning tools",
        epilog="""\
examples:
  amussis export --format sarif
  amussis export --format sarif --output results.sarif

Only open, unsuppressed findings are exported; suppressed and resolved
records are omitted. Findings without a recorded line export as
file-level locations.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_export.add_argument("--state", type=str, default=None, help="Path to state file")
    p_export.add_argument(
        "--format",
        choices=["sarif"],
        default="sarif",
        help="Export format (default: sarif)",
    )
    p_export.add_argument(
        "--output",
        type=str,
        metavar="FILE",
        help="Write to FILE instead of stdout",
    )


def _add_suppress_parser(sub) -> None:
    p_suppress = sub.add_parser(
        "suppress", help="Permanently silence issues matching a pattern (false positives / accepted debt)"
    )
    p_suppress.add_argument(
        "pattern",
        help=(
            "File path, glob, or detector::prefix. Use detector::*::rule to keep "
            "a suppression across file moves."
        ),
    )
    p_suppress.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required attestation: a substantive statement (at least 10 "
            "characters, not a placeholder) of what you did and why this "
            "is right, recorded on the audit log."
        ),
    )
    p_suppress.add_argument("--state", type=str, default=None, help="Path to state file")


def _add_exclude_parser(sub) -> None:
    p_exclude = sub.add_parser(
        "exclude", help="Exclude paths from scanning entirely"
    )
    p_exclude.add_argument("pattern", help="Path pattern to exclude from scanning")
    p_exclude.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required attestation: a substantive statement (at least 10 "
            "characters, not a placeholder) of what you did and why this "
            "is right, recorded on the audit log."
        ),
    )


def _add_skill_parser(sub) -> None:
    p_skill = sub.add_parser(
        "skill",
        help="Install the bundled skill document, or print its location",
        epilog="""\
examples:
  amussis skill install                  # copy into the detected harness skills dir
  amussis skill install --path DIR       # copy into DIR/amussis/SKILL.md
  amussis skill path                     # print the bundled skill's package path""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    skill_sub = p_skill.add_subparsers(dest="skill_action")
    p_install = skill_sub.add_parser(
        "install",
        help=(
            "Copy the bundled SKILL.md into <dir>/amussis/SKILL.md. "
            "Without --path, the first existing harness skills directory "
            "(.agents/skills, .claude/skills, .omp/skills, .codex/skills) "
            "wins; otherwise .agents/skills is created."
        ),
    )
    p_install.add_argument(
        "--path",
        type=str,
        default=None,
        metavar="DIR",
        help=SKILL_PATH_HELP,
    )
    p_install.add_argument(
        "--force",
        action="store_true",
        help=(
            "Replace an existing SKILL.md even when it is not an amussis "
            "skill, is unstamped, or carries a newer version stamp"
        ),
    )
    add_json_flag(p_install)
    p_path = skill_sub.add_parser(
        "path",
        help="Print the bundled skill document's package path and version",
    )
    add_json_flag(p_path)
