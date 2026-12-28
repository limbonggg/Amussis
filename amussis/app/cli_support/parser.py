"""CLI parser construction helpers."""

from __future__ import annotations

import argparse
import platform
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as get_version
from typing import Any

from amussis.app.cli_support.parser_groups import (
    _add_backlog_parser,
    _add_export_parser,
    _add_config_parser,
    _add_detect_parser,
    _add_dev_parser,
    _add_exclude_parser,
    _add_autofix_parser,
    _add_langs_parser,
    _add_move_parser,
    _add_next_parser,
    _add_plugins_parser,
    _add_review_parser,
    _add_scan_parser,
    _add_show_parser,
    _add_skill_parser,
    _add_status_parser,
    _add_suppress_parser,
    _add_tree_parser,
    _add_viz_parser,
    _add_zone_parser,
    _lang_option_help,
)
from amussis import __version__
from amussis.base.exec_resolution import harden_process_against_environ_readback
from amussis.base.tool_execution_policy import KNOWN_TOOL_CAPABILITIES
from amussis.app.cli_support.parser_groups_plan_impl import add_plan_parser

USAGE_EXAMPLES = """
workflow:
  scan       Run detectors, update state, show diff
  status     Score dashboard with dimension health
  next       Show the next execution item from the living plan (read-only)
  backlog    Show broader backlog items not currently in execution (read-only)
  plan       Living plan: prioritize, cluster, resolve, skip, annotate

investigate:
  show       Dig into issues by file/dir/detector/ID
  tree       Annotated codebase tree (zoom with --focus)
  viz        Interactive HTML treemap
  detect     Run a single detector directly (bypass state)
  trend      Historical score trends, velocity, and regression analytics

improve:
  autofix    Auto-fix mechanical issues
  suppress   Suppress issues matching a pattern (operator-global)
  exclude    Exclude path pattern from scanning (operator-global)
  move       Move file/dir and update import references
  review     Holistic subjective review (LLM-based)

integrate:
  export     Export open findings as SARIF for code-scanning tools
  gate       Evaluate policy-as-code quality gate against project state
  skill      Install or locate the bundled skill document

configure:
  zone       Show/set zone classifications
  config     Project configuration
  state      Manage state storage backend (migrate, stats, verify)
  plugins    Inspect/manage which plugin files may execute
  langs      List language plugins
  dev        Developer utilities

examples:
  amussis scan
  amussis scan --skip-slow --profile ci
  amussis plan                        # prioritized markdown plan
  amussis plan queue                  # read-only compact table of execution items
  amussis plan backlog "src/foo.py"   # mutating: drop items from plan tracking
  amussis next --count 10             # read-only top 10 execution items
  amussis backlog --count 10          # read-only top 10 backlog items
  amussis show src/components/Modal.tsx
  amussis plan resolve "unused::src/foo.tsx::React" \\
    --note "removed import" --attest "Removed the unused import."
  amussis review --import issues.json --scan-after-import
"""


#: Subcommand copies of repeatable global options use a distinct dest:
#: argparse deletes a same-dest attribute before the subcommand action fires,
#: silently dropping values given before the subcommand. The top-level parser
#: folds the subcommand values back, in argv order (global first). Deeper
#: nested subcommands get a per-depth dest (``exclude_sub_2``, ...) so a leaf
#: copy cannot overwrite an intermediate copy before the fold runs.
_MERGED_SUBCOMMAND_DESTS = {
    "allow_tool_execution": "allow_tool_execution_sub",
    "exclude": "exclude_sub",
}


def _subcommand_dest(base: str, depth: int) -> str:
    """Destination for a repeatable global option copy at *depth*."""
    return base if depth == 1 else f"{base}_{depth}"


def _subcommand_depth(name: str, base: str) -> int | None:
    """Depth encoded in *name* for *base*, or ``None`` if unrelated."""
    if name == base:
        return 1
    prefix = f"{base}_"
    if name.startswith(prefix):
        suffix = name[len(prefix) :]
        if suffix.isdigit():
            return int(suffix)
    return None


class _NoAbbrevArgumentParser(argparse.ArgumentParser):
    """Argparse parser variant that disables long-option abbreviation."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def _merge_subcommand_options(self, namespace):
        # Subparsers parse into a local namespace that lacks the global
        # values (no ``command`` dest yet); merging there would write a
        # subcommand-only list that then overwrites the global one, so
        # only merge once the top-level parse has dispatched (`command`
        # present) and the subcommand values have been carried back.
        if not hasattr(namespace, "command"):
            return namespace
        present = list(vars(namespace))
        for dest, base_sub_dest in _MERGED_SUBCOMMAND_DESTS.items():
            sub_names = [
                (depth, name)
                for name in present
                if (depth := _subcommand_depth(name, base_sub_dest)) is not None
            ]
            sub_names.sort()
            merged: list[Any] = list(getattr(namespace, dest, None) or [])
            saw_sub_values = False
            for _, name in sub_names:
                sub_values = getattr(namespace, name, None)
                if sub_values:
                    merged.extend(sub_values)
                    saw_sub_values = True
                delattr(namespace, name)
            if saw_sub_values:
                setattr(namespace, dest, merged)
        return namespace

    def parse_args(self, args=None, namespace=None):
        return self._merge_subcommand_options(super().parse_args(args, namespace))

    def parse_known_args(self, args=None, namespace=None):
        namespace, remaining = super().parse_known_args(args, namespace)
        return self._merge_subcommand_options(namespace), remaining


#: Global flags on the top-level parser. Subcommands get a copy with
#: ``default=argparse.SUPPRESS`` so a value given before the command is not
#: overwritten by the subparser's default; duplicated copies that a subparser
#: already defines keep their own definition (and semantics).
_PROPAGATED_GLOBAL_OPTIONS = frozenset(
    {
        "--lang",
        "--exclude",
        "--log-level",
        "--trust-plugins",
        "--untrusted-project",
        "--allow-tool-execution",
    }
)


#: Top-level operator-lever commands whose positional pattern already owns the
#: operator-wide scope; inheriting ``--exclude`` would give them a second,
#: silently different exclusion lever.
_OPERATOR_LEVER_COMMANDS = frozenset({"suppress", "exclude"})


def _clone_global_option(
    subparser: argparse.ArgumentParser,
    action: argparse.Action,
    *,
    depth: int = 1,
) -> None:
    """Add *action* to *subparser* without shadowing a value parsed earlier."""
    merged_dest = _MERGED_SUBCOMMAND_DESTS.get(action.dest)
    dest = (
        action.dest if merged_dest is None else _subcommand_dest(merged_dest, depth)
    )
    kwargs: dict[str, Any] = {
        "dest": dest,
        "default": argparse.SUPPRESS,
        "help": action.help,
    }
    # Match exact action classes: ``_ExtendAction`` subclasses
    # ``_AppendAction`` but extends lists, so an isinstance check would
    # silently turn it into nested-list append semantics. Unknown subclasses
    # must fail loudly instead of acquiring nearby action semantics.
    if type(action) is argparse._StoreTrueAction:
        kwargs["action"] = "store_true"
        kwargs["required"] = bool(action.required)
    elif type(action) is argparse._StoreAction:
        kwargs["action"] = "store"
    elif type(action) is argparse._AppendAction:
        kwargs["action"] = "append"
    else:
        raise TypeError(
            "cannot propagate unsupported global option action "
            f"{type(action).__name__} for {action.option_strings}: "
            "extend _clone_global_option with its semantics"
        )
    if kwargs["action"] != "store_true":
        for attr in ("nargs", "const", "choices", "metavar", "type"):
            value = getattr(action, attr, None)
            if value is not None:
                kwargs[attr] = value
        kwargs["required"] = bool(action.required)
    subparser.add_argument(*action.option_strings, **kwargs)


def _subcommand_child_options(child: argparse.ArgumentParser) -> set[str]:
    return {
        option
        for child_action in child._actions
        for option in child_action.option_strings
    }


def _should_clone_global_option(
    global_action: argparse.Action,
    *,
    name: str,
    depth: int,
    defined: set[str],
) -> bool:
    if defined.intersection(global_action.option_strings):
        return False
    return not (
        depth == 1
        and name in _OPERATOR_LEVER_COMMANDS
        and "--exclude" in global_action.option_strings
    )


def _propagate_global_options_to_child(
    child: argparse.ArgumentParser,
    global_actions: list[argparse.Action],
    *,
    name: str,
    depth: int,
) -> None:
    defined = _subcommand_child_options(child)
    for global_action in global_actions:
        if _should_clone_global_option(
            global_action, name=name, depth=depth, defined=defined
        ):
            _clone_global_option(child, global_action, depth=depth)


def _propagate_global_options(parser: argparse.ArgumentParser) -> None:
    """Give every subcommand parser the global flags it does not define.

    Argparse only accepts an option on the parser it was declared on, so
    ``amussis status --lang python`` exited 2 while ``amussis scan --lang
    python`` worked only because scan carried a hand-written copy. Copies are
    installed recursively (nested subcommands included) with ``SUPPRESS``
    defaults, so the spelling keeps one meaning in both positions.
    Repeatable options get a destination per nesting depth so every copy's
    values survive until the top-level parser folds them in argv order.
    ``suppress`` and ``exclude`` already own an operator-wide pattern lever,
    so their depth-1 parsers do not inherit the global ``--exclude``.
    """
    global_actions = [
        action
        for action in parser._actions
        if _PROPAGATED_GLOBAL_OPTIONS.intersection(action.option_strings)
    ]
    seen: set[int] = set()

    def walk(current: argparse.ArgumentParser, depth: int) -> None:
        if id(current) in seen:
            return
        seen.add(id(current))
        for action in current._actions:
            if not isinstance(action, argparse._SubParsersAction):
                continue
            for name, child in action.choices.items():
                _propagate_global_options_to_child(
                    child, global_actions, name=name, depth=depth
                )
                walk(child, depth + 1)

    walk(parser, 1)


def cli_version_string() -> str:
    """Return the best available CLI version label.

    Public so ``cli.main`` can answer ``--version`` without building the parser.
    """
    try:
        version_label = f"amussis {get_version('amussis')}"
    except PackageNotFoundError:
        version_label = (
            f"amussis {__version__}" if __version__ else "amussis (version unknown)"
        )
    # ``--version`` exits before the parser is built: this string getter
    # is the other early funnel of the production entry, so the process
    # hardening (non-dumpable parent while the review anchor key is set,
    # Linux) fires here too instead of only in create_parser.
    harden_process_against_environ_readback()
    return f"{version_label}\nPython {platform.python_version()} at {sys.executable}"


def create_parser(*, langs: list[str], detector_names: list[str]) -> argparse.ArgumentParser:
    """Build top-level CLI parser with all subcommands."""

    # Before the CLI can dispatch anything that spawns a child tool: when
    # the reviewed anchor key is in our environment, make this process
    # non-dumpable (Linux) so a same-uid child cannot read the key back
    # from /proc/<ppid>/environ. No-op otherwise and on non-Linux.
    harden_process_against_environ_readback()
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
    parser.add_argument(
        "--untrusted-project",
        action="store_true",
        default=False,
        help=(
            "Treat the scanned project as untrusted for this run: external "
            "tools that execute project code/config/builds, fetch from a "
            "registry, or wrap a configured CLI run only with a matching "
            "--allow-tool-execution capability; refused tools reduce "
            "coverage instead of running. Operator decision only: never "
            "read from the scanned repository's config file."
        ),
    )
    parser.add_argument(
        "--allow-tool-execution",
        action="append",
        default=None,
        choices=sorted(KNOWN_TOOL_CAPABILITIES),
        metavar="CAPABILITY",
        help=(
            "Allow one tool-execution capability in --untrusted-project "
            "mode (repeatable): reads_project_config, executes_project_tool, "
            "executes_project_build, network, cli."
        ),
    )
    sub = parser.add_subparsers(
        dest="command",
        parser_class=_NoAbbrevArgumentParser,
    )
    _add_scan_parser(sub, langs)
    _add_status_parser(sub)
    _add_next_parser(sub)
    _add_backlog_parser(sub)
    add_plan_parser(sub)
    _add_show_parser(sub)
    _add_tree_parser(sub)
    _add_viz_parser(sub)
    _add_detect_parser(sub, detector_names)
    _add_autofix_parser(sub, langs)
    _add_suppress_parser(sub)
    _add_exclude_parser(sub)
    _add_move_parser(sub)
    _add_review_parser(sub)
    _add_zone_parser(sub)
    _add_config_parser(sub)
    _add_plugins_parser(sub)
    _add_langs_parser(sub)
    _add_dev_parser(sub)
    _add_export_parser(sub)
    _add_skill_parser(sub)
    from amussis.app.cli_support.parser_groups_v1 import register_v1_parsers

    register_v1_parsers(sub)
    _propagate_global_options(parser)
    return parser


__all__ = ["USAGE_EXAMPLES", "cli_version_string", "create_parser"]
