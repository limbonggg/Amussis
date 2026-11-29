"""move command: move a file or directory and update all import references."""

from __future__ import annotations

import argparse
from pathlib import Path

from amussis.languages import framework as lang_mod
from amussis.app.commands.helpers.state import refuse_move_path_outside_project
from amussis.app.commands.move.apply import apply_file_move
from amussis.app.commands.move.directory import run_directory_move
from amussis.app.commands.move.language import (
    load_lang_move_module,
    resolve_lang_for_file_move,
    resolve_move_verify_hint,
    supported_ext_hint,
)
from amussis.app.commands.move.planning import (
    compute_replacements,
    resolve_dest,
)
from amussis.app.commands.move.reporting import print_file_move_plan
from amussis.base.discovery.file_paths import (
    rel,
    resolve_path,
)
from amussis.base.exception_sets import CommandError, EXIT_USAGE
from amussis.base.output.terminal import colorize


def cmd_move(args: argparse.Namespace) -> None:
    """Move a file or directory and update all import references."""
    source_rel = args.source
    source_abs = resolve_path(source_rel)
    source_path = Path(source_abs)

    # Both ends are checked before anything is read, planned or written: the
    # source is deleted where it was, so an outside source is a file this
    # project never had, and an outside destination is a file no later import
    # rewrite will ever find.
    refuse_move_path_outside_project(source_abs, role="source")

    if source_path.is_dir():
        refuse_move_path_outside_project(resolve_path(args.dest), role="destination")
        return _cmd_move_dir(args, source_abs)

    if not source_path.is_file():
        raise CommandError(
            f"Source not found: {rel(source_abs)}", exit_code=EXIT_USAGE
        )

    dest_abs = resolve_dest(source_rel, args.dest, resolve_path)
    refuse_move_path_outside_project(dest_abs, role="destination")
    if Path(dest_abs).exists():
        raise CommandError(
            f"Destination already exists: {rel(dest_abs)}", exit_code=EXIT_USAGE
        )

    dry_run = getattr(args, "dry_run", False)

    lang_name = resolve_lang_for_file_move(source_abs, args)
    if not lang_name:
        raise CommandError(
            "Cannot detect language. Use --lang or ensure file has one of: "
            f"{supported_ext_hint()}",
            exit_code=EXIT_USAGE,
        )

    lang = lang_mod.get_lang(lang_name)
    move_mod = load_lang_move_module(lang_name)

    scan_path = Path(resolve_path(lang.default_src))
    importer_changes, self_changes = compute_replacements(
        move_mod,
        source_abs,
        dest_abs,
        lang.build_dep_graph(scan_path),
    )

    print_file_move_plan(source_abs, dest_abs, importer_changes, self_changes)
    if dry_run:
        print(colorize("  Dry run — no files modified.", "yellow"))
        return

    apply_file_move(source_abs, dest_abs, importer_changes, self_changes)

    print(colorize("  Done.", "green"))
    verify_hint = resolve_move_verify_hint(move_mod)
    if verify_hint:
        print(colorize(f"  Run `{verify_hint}` to verify.", "dim"))
    print()


def _cmd_move_dir(args, source_abs: str):
    """Move a directory (package) and update all import references."""
    run_directory_move(args, source_abs, resolve_path)
