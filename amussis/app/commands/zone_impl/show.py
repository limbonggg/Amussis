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


def _report_ignored_override_warnings(
    view: ZoneOverrideView,
    overrides: dict[str, str],
    ignored_values: list[tuple[str, object, str | None]],
) -> dict[str, str]:
    """Report ignored overrides and return the filtered applicable subset."""
    overrides = {
        key: value
        for key, value in overrides.items()
        if isinstance(key, str) and _is_valid_zone_value(value)
    }
    count = len(ignored_values)
    noun = "entry" if count == 1 else "entries"
    verb = "is" if count == 1 else "are"
    pronoun = "it" if count == 1 else "they"
    detail = ", ".join(
        f"{key}={value!r}"
        + (f" ({scope}, ignored)" if scope else " (ignored)")
        for key, value, scope in ignored_values[:3]
    )
    print(
        colorize(
            f"  Warning: {count} zone override {noun} {verb} ignored "
            f"because {pronoun} cannot apply: {detail}.",
            "yellow",
        )
    )
    ignored_global_keys = sorted(
        {
            key
            for mapping in (view.global_, view.legacy)
            for key, value in mapping.items()
            if not _is_valid_zone_value(value)
        }
    )
    if ignored_global_keys:
        target = (
            ignored_global_keys[0] if len(ignored_global_keys) == 1 else "<file>"
        )
        print(
            colorize(
                "  Remove ignored global entries with: "
                f"amussis zone clear --global {target}.",
                "yellow",
            )
        )
    return overrides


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


def _print_override_summary(
    view: ZoneOverrideView, overrides: dict[str, str]
) -> None:
    """Print stored and active override counts, warnings, and follow-up hints."""
    active_count = len(overrides)
    stored_project_keys = set(view.project)
    stored_global_keys = set(view.global_) | set(view.legacy)
    legacy_count = len(view.legacy)
    shadowed_count = sum(
        1
        for key in stored_project_keys & stored_global_keys
        if _is_valid_zone_value(_global_zone_value(view, key))
    )
    other_buckets = view.other_projects
    other_count = sum(len(bucket) for bucket in other_buckets.values())

    if active_count:
        print(colorize(f"  Overrides active here: {active_count}", "dim"))
    else:
        print(colorize("  No zone overrides active here.", "dim"))

    if stored_project_keys or stored_global_keys:
        stored = (
            f"  Stored scopes: {len(stored_project_keys)} in this project, "
            f"{len(stored_global_keys)} global"
        )
        if legacy_count:
            stored += f" ({legacy_count} legacy)"
        if shadowed_count:
            noun = "entry is" if shadowed_count == 1 else "entries are"
            stored += f" — {shadowed_count} global {noun} shadowed here"
        print(colorize(stored, "dim"))
    if other_count:
        print(
            colorize(
                f"  Other projects: {other_count} override(s) in "
                f"{len(other_buckets)} project(s) — not applied here.",
                "dim",
            )
        )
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
