"""Terminal output for zone set/clear/adopt mutations."""

from __future__ import annotations

from pathlib import Path

from amussis.base import config as config_mod
from amussis.base.config import ConfigView
from amussis.base.config.zone_scope import ZoneOverrideRemoval, ZoneOverrideView
from amussis.base.config.zone_scope import canonical_project_key
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize

from .common import (
    _global_zone_value,
    _invalid_global_sentence,
    _is_valid_zone_value,
    _warn_scores_may_be_stale,
)


def _print_operator_config_line(prefix: str, *, suffix: str = "") -> None:
    print(
        colorize(
            f"  {prefix}{config_mod.operator_config_path()}{suffix}",
            "dim",
        )
    )


def _print_rezoned_issues(affected: int, config: dict) -> None:
    print(
        colorize(
            f"  {affected} open issue(s) on that file are re-zoned on the next "
            "scan; their records stay in the state until then.",
            "dim",
        )
    )
    _warn_scores_may_be_stale(ConfigView.from_mapping(config))


def _print_shadow_zone_notice(key: str, shadow_zone: str, filepath: str) -> None:
    if _is_valid_zone_value(shadow_zone):
        print(
            colorize(
                f"  Shadows the global override '{shadow_zone}' (applies "
                "to every project); remove it for all projects with "
                "`amussis zone clear --global <file>`.",
                "yellow",
            )
        )
        return
    print(
        colorize(
            f"  {_invalid_global_sentence(key, shadow_zone, filepath)}",
            "yellow",
        )
    )


def _print_zone_set_summary(
    *,
    key: str,
    zone_value: str,
    project_key: str,
    shadow_zone: str | None,
    previous_project: str | None,
    affected: int,
    config: dict,
    filepath: str,
) -> None:
    print(f"  Set {key} → {zone_value} in this project")
    print(colorize(f"  Project: {project_key}", "dim"))
    if shadow_zone is not None:
        _print_shadow_zone_notice(key, shadow_zone, filepath)
    if previous_project is not None and previous_project != zone_value:
        print(
            colorize(
                f"  Replaced this project's previous override "
                f"'{previous_project}'.",
                "dim",
            )
        )
    _print_operator_config_line(
        "Recorded in the operator config: ", suffix=" -- this project only."
    )
    _print_rezoned_issues(affected, config)


def _print_global_guidance(
    global_key: str, filepath: str, view: ZoneOverrideView
) -> None:
    global_zone = _global_zone_value(view, global_key)
    if global_zone is None:
        return
    if _is_valid_zone_value(global_zone):
        print(
            colorize(
                f"  A global override '{global_zone}' applies to every "
                "project. Remove it everywhere with: "
                f"amussis zone clear --global {filepath}",
                "yellow",
            )
        )
        print(
            colorize(
                f"  To keep it only here instead: "
                f"amussis zone adopt {filepath}",
                "dim",
            )
        )
        return
    print(
        colorize(
            f"  {_invalid_global_sentence(global_key, global_zone, filepath)}",
            "yellow",
        )
    )


def _report_missing_project_override(
    filepath: str,
    candidates: list[tuple[Path, str]],
    view: ZoneOverrideView,
) -> None:
    existing = next((c for c, _ in candidates if c.exists()), None)
    if existing is None:
        raise UsageError(
            f"No zone override for {filepath} in this project, and no such "
            "file in the project."
        )
    if not existing.is_file():
        raise UsageError(
            f"Zone overrides apply to single files; {filepath} is a "
            "directory."
        )
    global_key = next(
        (
            key
            for _, key in candidates
            if key in view.global_ or key in view.legacy
        ),
        None,
    )
    print(
        colorize(
            f"  No override found in this project for {candidates[0][1]}",
            "yellow",
        )
    )
    if global_key is not None:
        _print_global_guidance(global_key, filepath, view)


def _print_remaining_global(
    override_key: str,
    remaining_global: str,
    filepath: str,
) -> None:
    if _is_valid_zone_value(remaining_global):
        print(
            colorize(
                f"  Global override '{remaining_global}' remains "
                "and applies to every project again.",
                "yellow",
            )
        )
        return
    print(
        colorize(
            "  "
            + _invalid_global_sentence(
                override_key, remaining_global, filepath
            ),
            "yellow",
        )
    )


def _print_zone_clear_result(
    *,
    override_key: str,
    filepath: str,
    root: Path,
    removal: ZoneOverrideRemoval,
    config: dict,
) -> None:
    print(f"  Cleared override for {override_key} in this project")
    print(colorize(f"  Project: {canonical_project_key(project_root=root)}", "dim"))
    if removal.remaining_global is not None:
        _print_remaining_global(override_key, removal.remaining_global, filepath)
    else:
        print(colorize("  The file is classified again on the next scan.", "dim"))
    _print_operator_config_line("Removed from the operator config: ")
    _warn_scores_may_be_stale(ConfigView.from_mapping(config))


def _print_zone_adopt_result(
    *,
    key: str,
    adopted: str | None,
    zone_value: str,
    project_key: str,
    affected: int,
    config: dict,
) -> None:
    print(
        f"  Adopted global override for {key} → {adopted or zone_value} "
        "into this project"
    )
    print(colorize(f"  Project: {project_key}", "dim"))
    print(
        colorize(
            "  Other projects stop inheriting this override: it now applies "
            "only here; they classify the file by rules unless they have "
            "their own override.",
            "yellow",
        )
    )
    _print_operator_config_line("Recorded in the operator config: ")
    _print_rezoned_issues(affected, config)
