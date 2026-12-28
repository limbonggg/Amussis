"""Terminal reporting helpers for move command plans."""

from __future__ import annotations

from amussis.app.commands.helpers.rendering import print_replacement_groups
from amussis.app.commands.move.planning import (
    DirectoryMovePlan,
    summarize_directory_plan,
)
from amussis.base.discovery.file_paths import rel
from amussis.base.output.terminal import colorize


def print_file_move_plan(
    source_abs: str,
    dest_abs: str,
    importer_changes: dict[str, list[tuple[str, str]]],
    self_changes: list[tuple[str, str]],
) -> None:
    """Print the move plan: summary, self-imports, and importer changes."""
    total_files = len(importer_changes) + (1 if self_changes else 0)
    total_replacements = sum(len(r) for r in importer_changes.values()) + len(
        self_changes
    )

    print(colorize(f"\n  Move: {rel(source_abs)} → {rel(dest_abs)}", "bold"))
    print(
        colorize(
            f"  {total_replacements} import replacements across {total_files} files\n",
            "dim",
        )
    )

    if self_changes:
        print(colorize(f"  Own imports ({len(self_changes)} changes):", "cyan"))
        for old, new in self_changes:
            print(f"    {old}  →  {new}")
        print()

    if importer_changes:
        print_replacement_groups(
            importer_changes,
            title=f"  Importers ({len(importer_changes)} files):",
        )

    if not importer_changes and not self_changes:
        print(
            colorize(
                "  No import references found — only the file will be moved.", "dim"
            )
        )
        print()


def _print_directory_summary(
    source_abs: str, dest_abs: str, plan: DirectoryMovePlan
) -> None:
    total_changes, total_replacements = summarize_directory_plan(plan)
    print(
        colorize(f"\n  Move directory: {rel(source_abs)}/ → {rel(dest_abs)}/", "bold")
    )
    print(colorize(f"  {len(plan.file_moves)} files in package", "dim"))
    print(
        colorize(
            f"  {total_replacements} import replacements across {total_changes} files\n",
            "dim",
        )
    )


def _print_self_import_changes(
    self_changes: dict[str, list[tuple[str, str]]],
) -> None:
    self_replacements = sum(len(v) for v in self_changes.values())
    print(
        colorize(
            f"  Own imports ({self_replacements} changes across {len(self_changes)} files):",
            "cyan",
        )
    )
    for src_file, changes in sorted(self_changes.items()):
        print(f"    {rel(src_file)}:")
        for old, new in changes:
            print(f"      {old}  →  {new}")
    print()


def _has_directory_changes(plan: DirectoryMovePlan) -> bool:
    return bool(
        plan.external_changes or plan.intra_package_changes or plan.self_changes
    )


def print_directory_move_plan(
    source_abs: str, dest_abs: str, plan: DirectoryMovePlan
) -> None:
    """Print a directory move summary with grouped replacement breakdowns."""
    _print_directory_summary(source_abs, dest_abs, plan)
    if plan.self_changes:
        _print_self_import_changes(plan.self_changes)
    if plan.intra_package_changes:
        intra_replacements = sum(len(v) for v in plan.intra_package_changes.values())
        print_replacement_groups(
            plan.intra_package_changes,
            title=(
                "  Intra-package imports "
                f"({intra_replacements} changes across {len(plan.intra_package_changes)} files):"
            ),
        )
    if plan.external_changes:
        print_replacement_groups(
            plan.external_changes,
            title=f"  External importers ({len(plan.external_changes)} files):",
        )
    if not _has_directory_changes(plan):
        print(
            colorize(
                "  No import references found — only the directory will be moved.",
                "dim",
            )
        )
        print()


__all__ = ["print_directory_move_plan", "print_file_move_plan"]
