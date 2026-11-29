"""zone command: show/set/clear per-file zone classifications.

Setting a zone whose policy takes findings out of any scoring channel is a
scope lever and takes a `suppress`-style attestation. Which zones those are is
a property of ``ZONE_POLICIES`` -- ``FINDING_REMOVING_ZONE_VALUES`` derives the
set, so no name list here can rot -- and it is wider than the set of zones that
exclude a file from the denominator: ``script`` skips four detectors while
staying in the score. Neither direction re-measures the score here: the
override lands in the operator config (it decides which findings leave a
scoring channel, so the scanned repository must not be able to ship it), the
attestation in the state audit log, and the next scan rebuilds the zone map and
the denominators together.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
    record_attested_lever,
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.rendering import print_agent_plan
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import ScanRequiredError, state_path
from amussis.app.commands.helpers.state_persistence import (
    save_config_or_exit,
)
from amussis.base import config as config_mod
from amussis.base.discovery.file_paths import rel_to_project, resolve_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError, EXIT_USAGE, UsageError
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_config_staleness
from amussis.engine._state.schema import work_items_of
from amussis.engine.work_queue import ATTEST_EXAMPLE
from amussis.engine.contracts.zones import (
    FINDING_REMOVING_ZONE_VALUES,
    ZONE_POLICIES,
    FileZoneMap,
    Zone,
    normalize_zone,
)


def cmd_zone(args: argparse.Namespace) -> None:
    """Handle zone subcommands: show, set, clear."""
    action = getattr(args, "zone_action", None)
    if action in (None, "show"):
        _zone_show(args)
    elif action == "set":
        _zone_set(args)
    elif action == "clear":
        _zone_clear(args)
    else:
        raise CommandError(
            "Usage: amussis zone {show|set|clear}",
            exit_code=EXIT_USAGE,
        )


def _zone_overrides(config: dict) -> dict[str, str]:
    """Return the zone-override mapping, degrading malformed values to empty.

    ``load_config`` sources ``zone_overrides`` from the operator config, where
    a hand edit can still leave ``null`` (or a list/string). Every zone command
    must survive that: any non-mapping reads as "no overrides".

    A wrong-typed value is reported so the user can repair the file instead of
    silently losing their overrides. ``null`` is the documented "no overrides"
    spelling and stays quiet.

    The returned dict is stored back on *config* when the original value was
    unusable, so callers see a mapping and the operator write below starts from
    one.
    """
    raw = config.get("zone_overrides")
    if isinstance(raw, dict):
        return raw
    if raw is not None:
        print(
            colorize(
                "  Warning: ignoring malformed 'zone_overrides' in config "
                f"(expected an object, got {type(raw).__name__}); "
                "no overrides are active.",
                "yellow",
            )
        )
    overrides: dict[str, str] = {}
    config["zone_overrides"] = overrides
    return overrides


def _require_operator_scope_target() -> None:
    """Refuse before anything is written when the operator config is in-tree.

    ``mutate_operator_config`` performs the same check, but by then the
    ``needs_rescan`` marker and the audit entry are already on disk -- a
    project claiming its scores are stale for a lever that never moved. The
    predicate and its message live in ``base/config/operator.py`` so this
    pre-flight refusal and the write-side refusal cannot drift.
    """
    try:
        config_mod.require_out_of_tree_operator_config()
    except config_mod.OperatorConfigInTreeError as exc:
        raise UsageError(f"could not write operator config: {exc}") from exc


def _persist_zone_override(key: str, zone_value: str) -> None:
    """Write one override to the operator config under its lock.

    ``save_config`` deliberately drops operator-scoped keys, so the project
    save carries only ``needs_rescan``. The authoritative document is reloaded
    inside the mutator: a concurrent ``zone set``/``zone clear`` must survive.
    """

    def _apply(current: dict) -> None:
        overrides = current.get("zone_overrides")
        if not isinstance(overrides, dict):
            overrides = {}
        overrides[key] = zone_value
        current["zone_overrides"] = overrides

    try:
        config_mod.mutate_operator_config(_apply)
    except config_mod.OperatorConfigInTreeError as exc:
        # Same split as the pre-flight check: operator-fixable -> usage (2).
        raise UsageError(f"could not write operator config: {exc}") from exc
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc


def _forget_zone_override(key: str) -> None:
    """Remove one override from the operator config under its lock."""

    def _apply(current: dict) -> None:
        overrides = current.get("zone_overrides")
        if isinstance(overrides, dict):
            overrides.pop(key, None)

    try:
        config_mod.mutate_operator_config(_apply)
    except config_mod.OperatorConfigInTreeError as exc:
        raise UsageError(f"could not write operator config: {exc}") from exc
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc


def _zone_show(args: argparse.Namespace):
    """Show zone classifications for all scanned files."""
    state_file = state_path(args)
    # ``state_path`` returns ``None`` when no ``--state``, no detectable
    # language and no single language state file exist. ``.exists()`` on that
    # used to raise ``AttributeError`` -- a traceback, exit 1, for exactly the
    # "you have not scanned yet" case this branch is meant to explain.
    if state_file is None or not state_file.exists():
        raise ScanRequiredError("No state file found — run a scan first.")
    lang = resolve_lang(args)
    if not lang or not lang.file_finder:
        raise ScanRequiredError("No language detected — run a scan first.")

    path = Path(args.path)
    overrides = _zone_overrides(command_runtime(args).config)

    files = lang.file_finder(path)
    # Discovery keys are project-root-relative (as are the stored override
    # keys); anchoring them at the CWD would escape the project and hide both
    # the classification and the override marker when run from a subdirectory.
    zone_map = FileZoneMap(
        files, lang.zone_rules, rel_fn=rel_to_project, overrides=overrides or None
    )

    # Group files by zone
    by_zone: dict[str, list[str]] = {}
    for f in sorted(files, key=rel_to_project):
        zone = zone_map.get(f)
        by_zone.setdefault(zone.value, []).append(f)

    total = len(files)
    print(colorize(f"\nZone classifications ({total} files)\n", "bold"))

    for zone_val in ["production", "test", "config", "generated", "script", "vendor"]:
        zone_files = by_zone.get(zone_val, [])
        if not zone_files:
            continue
        print(colorize(f"  {zone_val} ({len(zone_files)} files)", "bold"))
        for f in zone_files:
            rp = rel_to_project(f)
            is_override = rp in overrides
            suffix = colorize(" (override)", "cyan") if is_override else ""
            print(f"    {rp}{suffix}")
        print()

    if overrides:
        print(colorize(f"  {len(overrides)} override(s) active", "dim"))
    print(colorize("  Override: amussis zone set <file> <zone>", "dim"))
    print(colorize("  Clear:    amussis zone clear <file>", "dim"))
    print_agent_plan(
        ["Fix misclassified files, then re-scan."],
        next_command="amussis scan",
    )


def _zone_target_candidates(filepath: str) -> list[tuple[Path, str]]:
    """Return ``(absolute path, project-relative key)`` candidates for a path.

    Two spellings can name the same file: relative to the shell's CWD (what
    the user typed) and relative to the project root (the tool's own path
    grammar, and the spelling every stored override key uses). Both are
    resolved, and only candidates that stay inside the project root are
    offered -- a path that escapes it can never match a discovery key, so
    persisting it would create an override nothing ever applies.
    """
    root = Path(get_project_root()).resolve()
    raw = Path(filepath)
    resolved_candidates = [Path(filepath).resolve()]
    if not raw.is_absolute():
        resolved_candidates.append(Path(resolve_path(filepath)))
    candidates: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for candidate in resolved_candidates:
        if not candidate.is_relative_to(root):
            continue
        key = rel_to_project(candidate)
        if key in seen:
            continue
        seen.add(key)
        candidates.append((candidate, key))
    if not candidates:
        raise UsageError(
            f"Path is outside the project: {filepath} (project root: {root})"
        )
    return candidates


def _resolve_zone_target(filepath: str) -> tuple[Path, str]:
    """Return the file the user named and the key an override must use."""
    candidates = _zone_target_candidates(filepath)
    for candidate, key in candidates:
        if candidate.is_file():
            return candidate, key
    existing = next((c for c, _ in candidates if c.exists()), candidates[0][0])
    if existing.exists():
        raise UsageError(
            f"Zone overrides apply to a single file, not a directory: {filepath}"
        )
    raise UsageError(
        f"No such file in the project: {filepath} (resolved to {existing})"
    )


def _open_issue_count(state, key: str, resolved: Path) -> int:
    """Count the open issues a zone override touches (read-only)."""
    issues = work_items_of(state)
    if not isinstance(issues, dict):
        return 0
    targets = {key, str(resolved)}
    return sum(
        1
        for issue in issues.values()
        if isinstance(issue, dict)
        and issue.get("status") == "open"
        and str(issue.get("file", "")) in targets
    )


def _warn_scores_may_be_stale(config: dict) -> None:
    """Tell the user the published score predates the change."""
    warning = check_config_staleness(config)
    if warning:
        print(colorize(f"  {warning}", "yellow"))


def _zone_effect_summary(zone_value: str) -> str:
    """Describe what zoning into *zone_value* does, from the policy table.

    The refusal has to name the effect the user is buying, and the effect is a
    property of the policy, not of the zone's name: the excluded zones take the
    file out of the denominator as well as out of the detectors, while
    ``script`` raises the published score by deleting findings and leaves the
    file in the denominator. Recomputing the sentence from ``ZONE_POLICIES`` is
    the only way the message cannot claim an exclusion the policy does not
    perform -- the "excludes from scoring" wording was false for ``script``.

    Every branch is derived, so a future policy shape (a zone that excludes
    without skipping, or skips a single detector) gets a true sentence rather
    than one written for today's table.
    """
    zone = normalize_zone(zone_value)
    policy = ZONE_POLICIES.get(zone) if zone is not None else None
    if policy is None:
        # Only reachable for a zone value the validation above accepts but the
        # table does not describe; the gate fired, so the premise holds.
        return "removes findings from a scoring channel"
    count = len(policy.skip_detectors)
    removal = (
        f"removes that file's findings from {count} detector"
        f"{'s' if count != 1 else ''}"
    )
    if count and policy.exclude_from_score:
        return f"{removal} and excludes the file from the score denominator"
    if count:
        return f"{removal} while the file stays in the score denominator"
    if policy.exclude_from_score:
        return "excludes the file from the score denominator"
    # No scoring channel loses anything: this is why `production` is ungated.
    return "removes no findings from scoring"


def _zone_set(args: argparse.Namespace):
    """Set a zone override for a file.

    The override is a *scan-time* fact: the zone map is rebuilt from the file
    list on the next scan and the detectors re-run against it. This command
    records the intent and marks the config stale; it never restamps the
    stored findings itself.
    """
    filepath = args.zone_path
    zone_value = args.zone_value

    # Validate zone value
    valid_zones = {z.value for z in Zone}
    if zone_value not in valid_zones:
        raise CommandError(
            f"Invalid zone: {zone_value}. Valid: {', '.join(sorted(valid_zones))}",
            exit_code=EXIT_USAGE,
        )

    resolved, key = _resolve_zone_target(filepath)

    # Zoning a file into a zone whose policy removes findings is the same lever
    # `suppress` pulls -- and it carries the same attestation. The predicate is
    # derived from ZONE_POLICIES, never a name list: the old
    # `EXCLUDED_ZONE_VALUES` test answered the *denominator* question and left
    # `script` (four skipped detectors, still in the denominator) ungated, so
    # `zone set <file> script` raised the published score with no attestation
    # and no audit entry. Ungated, 209 `zone set ... test` calls walked the
    # ceiling from 57.4 to 99.8 without changing a line of code.
    attestation: str | None = None
    if zone_value in FINDING_REMOVING_ZONE_VALUES:
        attestation = getattr(args, "attest", None)
        if not validate_attestation(
            attestation,
            required_phrases=JUDGMENT_ATTESTATION_PHRASES,
            any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
        ):
            show_attestation_requirement(
                "Zone",
                attestation,
                ATTEST_EXAMPLE,
                required_phrases=JUDGMENT_ATTESTATION_PHRASES,
                any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
            )
            raise UsageError(
                f"Setting zone '{zone_value}' requires a valid attestation: it "
                f"{_zone_effect_summary(zone_value)}."
            )

    runtime = command_runtime(args)
    config = runtime.config
    # The write destination is checked before anything is marked, recorded or
    # written: a refusal after the audit entry and marker would leave a project
    # claiming staleness for a lever that never moved (D-9c).
    _require_operator_scope_target()
    affected = _open_issue_count(runtime.state, key, resolved)
    # The audit entry lands before the lever: if the config save below fails,
    # this is a truthful record of an attested attempt, where the old
    # audit-last order could persist a moved lever with no record of who
    # authorised it.
    if attestation is not None:
        record_attested_lever(
            runtime.state_path,
            command="zone set",
            subject=key,
            attestation=attestation,
            affected=affected,
        )

    _zone_overrides(config)[key] = zone_value
    # The score is not re-measured here: the zone map and the detectors'
    # denominators are rebuilt by the next scan, and until then the published
    # score stays the one the scan produced. ``save_config`` strips
    # operator-scoped keys, so only the marker reaches the project file.
    config["needs_rescan"] = True
    save_config_or_exit(config)
    _persist_zone_override(key, zone_value)

    print(f"  Set {key} → {zone_value}")
    print(
        colorize(
            f"  Recorded in the operator config: {config_mod.operator_config_path()}"
            " -- it applies to ALL projects scanned by this user.",
            "yellow",
        )
    )
    print(
        colorize(
            f"  {affected} open issue(s) on that file are re-zoned on the next "
            "scan; their records stay in the state until then.",
            "dim",
        )
    )
    _warn_scores_may_be_stale(config)


def _zone_clear(args: argparse.Namespace):
    """Clear a zone override for a file."""
    filepath = args.zone_path
    runtime = command_runtime(args)
    config = runtime.config
    overrides = _zone_overrides(config)

    candidates = _zone_target_candidates(filepath)
    override_key = next((key for _, key in candidates if key in overrides), None)
    if override_key is not None:
        _require_operator_scope_target()
        del overrides[override_key]
        config["needs_rescan"] = True
        save_config_or_exit(config)
        _forget_zone_override(override_key)
        print(f"  Cleared override for {override_key}")
        print(
            colorize(
                f"  Removed from the operator config: "
                f"{config_mod.operator_config_path()}",
                "dim",
            )
        )
        print(colorize("  The file is classified again on the next scan.", "dim"))
        _warn_scores_may_be_stale(config)
        return

    # No override to clear: say so -- but refuse a path that does not exist.
    # "No override found" for a typo is a wrong answer, and it hides the one
    # thing the user can act on.
    existing = next((c for c, _ in candidates if c.exists()), None)
    if existing is None or not existing.is_file():
        raise UsageError(
            f"No zone override for {filepath}, and no such file in the project."
        )
    print(colorize(f"  No override found for {candidates[0][1]}", "yellow"))
