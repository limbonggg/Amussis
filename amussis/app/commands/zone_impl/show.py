"""Zone show rendering."""

from __future__ import annotations

import argparse
from pathlib import Path

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.rendering import print_agent_plan
from amussis.app.commands.helpers.state import ScanRequiredError, state_path
from amussis.base.config.zone_scope import ZoneOverrideView, canonical_project_key
from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.output.terminal import colorize
from amussis.engine.contracts.zones import FileZoneMap, Zone

from .common import (
    _global_zone_value,
    _ignored_zone_entries,
    _is_valid_zone_value,
    _operator_zone_view,
    _warn_malformed_zone_overrides,
    _zone_overrides,
)


def _filter_valid_overrides(overrides: dict[str, str]) -> dict[str, str]:
    return {
        key: value
        for key, value in overrides.items()
        if isinstance(key, str) and _is_valid_zone_value(value)
    }


def _plural_override_forms(count: int) -> tuple[str, str, str]:
    if count == 1:
        return "entry", "is", "it"
    return "entries", "are", "they"


def _format_ignored_override_entries(
    ignored_values: list[tuple[str, object, str | None]],
) -> str:
    return ", ".join(
        f"{key}={value!r}"
        + (f" ({scope}, ignored)" if scope else " (ignored)")
        for key, value, scope in ignored_values[:3]
    )


def _print_ignored_override_warning(
    ignored_values: list[tuple[str, object, str | None]],
) -> None:
    count = len(ignored_values)
    noun, verb, pronoun = _plural_override_forms(count)
    detail = _format_ignored_override_entries(ignored_values)
    print(
        colorize(
            f"  Warning: {count} zone override {noun} {verb} ignored "
            f"because {pronoun} cannot apply: {detail}.",
            "yellow",
        )
    )


def _ignored_global_override_keys(view: ZoneOverrideView) -> list[str]:
    return sorted(
        {
            key
            for mapping in (view.global_, view.legacy)
            for key, value in mapping.items()
            if not _is_valid_zone_value(value)
        }
    )


def _print_ignored_global_override_hint(ignored_keys: list[str]) -> None:
    if not ignored_keys:
        return
    target = ignored_keys[0] if len(ignored_keys) == 1 else "<file>"
    print(
        colorize(
            "  Remove ignored global entries with: "
            f"amussis zone clear --global {target}.",
            "yellow",
        )
    )


def _report_ignored_override_warnings(
    view: ZoneOverrideView,
    overrides: dict[str, str],
    ignored_values: list[tuple[str, object, str | None]],
) -> dict[str, str]:
    """Report ignored overrides and return the filtered applicable subset."""
    filtered = _filter_valid_overrides(overrides)
    _print_ignored_override_warning(ignored_values)
    _print_ignored_global_override_hint(_ignored_global_override_keys(view))
    return filtered


def _report_shadowed_project_overrides(
    view: ZoneOverrideView,
    overrides: dict[str, str],
) -> None:
    """Report project overrides shadowing otherwise valid global overrides."""
    for key in sorted(view.project):
        project_value = view.project[key]
        if _is_valid_zone_value(project_value):
            continue
        global_value = _global_zone_value(view, key)
        if global_value is None or not _is_valid_zone_value(global_value):
            continue
        if key in overrides and _is_valid_zone_value(overrides[key]):
            continue
        print(
            colorize(
                f"  Global override for {key} is '{global_value}', but this "
                f"project's entry is '{project_value}', which is not a valid "
                "zone and keeps it shadowed. Scans classify the file by rules "
                "until the project entry is cleared. Run "
                f"`amussis zone clear {key}` to restore the global.",
                "yellow",
            )
        )


def _report_override_warnings(
    view: ZoneOverrideView, overrides: dict[str, str]
) -> dict[str, str]:
    """Report unusable stored overrides and return the applicable subset."""
    ignored_values = _ignored_zone_entries(view, overrides)
    if ignored_values:
        overrides = _report_ignored_override_warnings(
            view, overrides, ignored_values
        )
    _report_shadowed_project_overrides(view, overrides)
    return overrides


def _print_zone_classifications(
    files: list[str],
    zone_map: FileZoneMap,
    overrides: dict[str, str],
    view: ZoneOverrideView,
) -> None:
    """Print each non-empty zone with its files and override sources."""
    by_zone: dict[str, list[str]] = {}
    for f in sorted(files, key=rel_to_project):
        zone = zone_map.get(f)
        by_zone.setdefault(zone.value, []).append(f)

    total = len(files)
    print(colorize(f"\nZone classifications ({total} files)\n", "bold"))
    print(colorize(f"  Project: {canonical_project_key()}", "dim"))

    for zone in Zone:
        zone_files = by_zone.get(zone.value, [])
        if not zone_files:
            continue
        print(colorize(f"  {zone.value} ({len(zone_files)} files)", "bold"))
        for f in zone_files:
            rp = rel_to_project(f)
            if rp in overrides and rp in view.project:
                suffix = colorize(" (override: project)", "cyan")
            elif rp in overrides and (rp in view.global_ or rp in view.legacy):
                suffix = colorize(" (override: global)", "cyan")
            elif rp in overrides:
                suffix = colorize(" (override)", "cyan")
            else:
                suffix = ""
            print(f"    {rp}{suffix}")
        print()


def _print_active_override_count(active_count: int) -> None:
    if active_count:
        print(colorize(f"  Overrides active here: {active_count}", "dim"))
    else:
        print(colorize("  No zone overrides active here.", "dim"))


def _format_stored_scope_summary(
    project_count: int,
    global_count: int,
    legacy_count: int,
    shadowed_count: int,
) -> str:
    stored = (
        f"  Stored scopes: {project_count} in this project, "
        f"{global_count} global"
    )
    if legacy_count:
        stored += f" ({legacy_count} legacy)"
    if shadowed_count:
        noun = "entry is" if shadowed_count == 1 else "entries are"
        stored += f" — {shadowed_count} global {noun} shadowed here"
    return stored


def _print_stored_scope_summary(
    view: ZoneOverrideView,
    stored_project_keys: set[str],
    stored_global_keys: set[str],
    legacy_count: int,
) -> None:
    if not (stored_project_keys or stored_global_keys):
        return
    shadowed_count = sum(
        1
        for key in stored_project_keys & stored_global_keys
        if _is_valid_zone_value(_global_zone_value(view, key))
    )
    print(
        colorize(
            _format_stored_scope_summary(
                len(stored_project_keys),
                len(stored_global_keys),
                legacy_count,
                shadowed_count,
            ),
            "dim",
        )
    )


def _print_other_projects_summary(other_buckets: dict[str, dict[str, str]]) -> None:
    other_count = sum(len(bucket) for bucket in other_buckets.values())
    if not other_count:
        return
    print(
        colorize(
            f"  Other projects: {other_count} override(s) in "
            f"{len(other_buckets)} project(s) — not applied here.",
            "dim",
        )
    )


def _print_override_summary(
    view: ZoneOverrideView, overrides: dict[str, str]
) -> None:
    """Print stored and active override counts, warnings, and follow-up hints."""
    stored_project_keys = set(view.project)
    stored_global_keys = set(view.global_) | set(view.legacy)
    _print_active_override_count(len(overrides))
    _print_stored_scope_summary(
        view,
        stored_project_keys,
        stored_global_keys,
        len(view.legacy),
    )
    _print_other_projects_summary(view.other_projects)
    _warn_malformed_zone_overrides(view)
    print(colorize("  Set:      amussis zone set <file> <zone>   (this project)", "dim"))
    print(colorize("  Adopt:    amussis zone adopt <file>       (move a valid global entry here)", "dim"))
    print(colorize("  Clear:    amussis zone clear <file>       (this project)", "dim"))
    print(colorize("  Global:   amussis zone clear --global <file>", "dim"))
    print_agent_plan(
        ["Fix misclassified files, then re-scan."],
        next_command="amussis scan",
    )


def zone_show(args: argparse.Namespace) -> None:
    """Show zone classifications for all scanned files."""
    state_file = state_path(args)
    if state_file is None or not state_file.exists():
        raise ScanRequiredError("No state file found — run a scan first.")
    lang = resolve_lang(args)
    if not lang or not lang.file_finder:
        raise ScanRequiredError("No language detected — run a scan first.")

    path = Path(args.path)
    config = command_runtime(args).settings
    overrides = _zone_overrides(config)
    view = _operator_zone_view()
    overrides = _report_override_warnings(view, overrides)

    files = lang.file_finder(path)
    zone_map = FileZoneMap(
        files, lang.zone_rules, rel_fn=rel_to_project, overrides=overrides or None
    )
    _print_zone_classifications(files, zone_map, overrides, view)
    _print_override_summary(view, overrides)


__all__ = ["zone_show"]
