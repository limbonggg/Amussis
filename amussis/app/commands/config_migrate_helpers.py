"""Output helpers kept beside :mod:`amussis.app.commands.config`.

Split out so the config command module stays within its size limit.
"""

from __future__ import annotations

from amussis.base.output.terminal import colorize, safe_display


def print_no_project_config(project_config: object) -> None:
    print(
        colorize(
            f"  No project config at {project_config} — nothing to migrate.",
            "yellow",
        )
    )


def print_nothing_to_migrate() -> None:
    print(colorize("  Nothing to migrate: no operator-scoped keys found.", "green"))


def print_migration_changes(
    migrated: dict, kept: list[str], apply_changes: bool
) -> None:
    if not migrated and not kept:
        return
    heading = (
        "\n  Migrating operator-scoped settings\n"
        if apply_changes
        else "\n  Operator-scoped settings found (dry run)\n"
    )
    print(colorize(heading, "bold"))
    for key, value in sorted(migrated.items()):
        print(f"  {key:<25} → operator scope  ({safe_display(value, limit=0)})")
    for key in sorted(kept):
        print(
            colorize(
                f"  {key:<25} kept existing operator value (repo value discarded)",
                "yellow",
            )
        )


def print_migration_footer(
    report: dict, migrated: dict, apply_changes: bool
) -> None:
    print(f"\n  Operator config: {report['operator_config']}")
    if report["pruned"] and migrated:
        print(f"  Project config:  {report['project_config']} (keys removed)")
    else:
        print(f"  Project config:  {report['project_config']} (no keys removed)")
    if migrated and not apply_changes:
        print(
            colorize(
                "  Re-run with --yes to move these keys and remove them from the "
                "project file.",
                "dim",
            )
        )
    print()
