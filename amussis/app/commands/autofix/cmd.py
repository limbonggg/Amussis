"""autofix command: auto-fix mechanical issues with fixer registry and pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path

from amussis.app.commands.autofix.preview import show_fix_dry_run_samples
from amussis.app.commands.helpers.state import refuse_target_outside_state_root
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize

from .apply_flow import (
    _apply_and_report,
    _detect,
    _print_fix_summary,
    _report_dry_run,
    _warn_uncommitted_changes,
)
from .apply_retro import _result_item_count
from .fixer_selection import resolve_fixer_config


def _print_fixer_list() -> None:
    """Print available fixers per language and exit.

    This is where the old ``autofix`` help epilog went: building that epilog
    resolved every language plugin during parser construction (~190 ms of cold
    start) to print mostly "none yet" (PLAN-B §3.2).
    """
    from amussis.app.cli_support.lang_manifest import LANG_NAMES
    from amussis.app.cli_support.parser_groups_admin import _fixer_help_lines

    for line in _fixer_help_lines(list(LANG_NAMES)):
        print(line)


def cmd_autofix(args: argparse.Namespace) -> None:
    """Auto-fix mechanical issues."""
    if getattr(args, "list_fixers", False):
        _print_fixer_list()
        return

    fixer_name = args.fixer
    if not fixer_name:
        raise UsageError(
            "No fixer specified. Run 'amussis autofix --list' to see the options."
        )

    dry_run = getattr(args, "dry_run", False)
    path = Path(args.path)
    # The fixer rewrites files under `path` and records the outcome in the
    # *cwd*-rooted state. Even a dry run writes query.json into this project's
    # .amussis, so an external target pollutes either way.
    refuse_target_outside_state_root(args, path, command="autofix")

    lang, fixer = resolve_fixer_config(args, fixer_name)

    if not dry_run:
        _warn_uncommitted_changes()
    entries = _detect(fixer, path)
    if not entries:
        print(colorize(f"No {fixer.label} found.", "green"))
        return

    fix_kwargs = {"path": path} if fixer.takes_scan_path else {}
    raw = fixer.fix(entries, dry_run=dry_run, **fix_kwargs)
    results = raw.entries
    skip_reasons = raw.skip_reasons
    total_items = sum(_result_item_count(r) for r in results)
    total_lines = sum(r.get("lines_removed", 0) for r in results)
    _print_fix_summary(fixer, results, total_items, total_lines, dry_run)

    if dry_run and results:
        show_fix_dry_run_samples(entries, results)

    if not dry_run:
        _apply_and_report(
            args,
            path,
            fixer,
            fixer_name,
            entries,
            results,
            total_items,
            lang,
            skip_reasons,
        )
    else:
        _report_dry_run(args, fixer_name, entries, results, total_items)
    print()
