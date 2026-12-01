"""Zone set/clear/adopt mutations with operator-config locking."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
    record_attested_lever,
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state_persistence import save_config_or_exit
from amussis.base import config as config_mod
from amussis.base.config.zone_scope import (
    ZoneOverrideConflictError,
    ZoneOverrideFormatError,
    ZoneOverrideNotFoundError,
    ZoneOverrideRemoval,
    ZoneOverrideView,
    adopt_zone_override,
    canonical_project_key,
    read_zone_overrides,
    remove_zone_override,
    write_zone_override,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError, EXIT_USAGE, UsageError
from amussis.base.output.terminal import colorize
from amussis.engine.contracts.zones import FINDING_REMOVING_ZONE_VALUES
from amussis.engine.work_queue import ATTEST_EXAMPLE

from .common import (
    _VALID_ZONE_VALUES,
    _global_zone_value,
    _invalid_global_sentence,
    _is_valid_zone_value,
    _open_issue_count,
    _operator_zone_view,
    _other_project_override_note,
    _resolve_zone_target,
    _warn_scores_may_be_stale,
    _zone_effect_summary,
    _zone_target_candidates,
)


def zone_set(args: argparse.Namespace):
    """Set a zone override for a file in the current project.

    The override is a *scan-time* fact: the zone map is rebuilt from the file
    list on the next scan and the detectors re-run against it. This command
    records the intent and marks the config stale; it never restamps the
    stored findings itself.
    """
    filepath = args.zone_path
    zone_value = args.zone_value

    if zone_value not in _VALID_ZONE_VALUES:
        raise CommandError(
            f"Invalid zone: {zone_value}. Valid: "
            f"{', '.join(sorted(_VALID_ZONE_VALUES))}",
            exit_code=EXIT_USAGE,
        )

    resolved, key = _resolve_zone_target(filepath)
    attestation = _require_zone_attestation(args, zone_value, "Setting")

    runtime = command_runtime(args)
    config = runtime.config
    _require_operator_scope_target()
    view = _operator_zone_view()
    _refuse_malformed_zone_overrides(view)

    root = get_project_root()
    project_key = canonical_project_key(project_root=root)
    shadow_zone = _global_zone_value(view, key)
    previous_project = view.project.get(key)

    affected = _open_issue_count(runtime.state, key, resolved)
    if attestation is not None:
        record_attested_lever(
            runtime.state_path,
            command="zone set",
            subject=key,
            attestation=attestation,
            affected=affected,
        )

    config["needs_rescan"] = True
    save_config_or_exit(config)
    _mutate_zone_overrides(
        lambda raw: write_zone_override(raw, key, zone_value, project_root=root)
    )

    print(f"  Set {key} → {zone_value} in this project")
    print(colorize(f"  Project: {project_key}", "dim"))
    if shadow_zone is not None:
        if _is_valid_zone_value(shadow_zone):
            print(
                colorize(
                    f"  Shadows the global override '{shadow_zone}' (applies "
                    "to every project); remove it for all projects with "
                    "`amussis zone clear --global <file>`.",
                    "yellow",
                )
            )
        else:
            print(
                colorize(
                    f"  {_invalid_global_sentence(key, shadow_zone, filepath)}",
                    "yellow",
                )
            )
    if previous_project is not None and previous_project != zone_value:
        print(
            colorize(
                f"  Replaced this project's previous override "
                f"'{previous_project}'.",
                "dim",
            )
        )
    print(
        colorize(
            f"  Recorded in the operator config: {config_mod.operator_config_path()}"
            " -- this project only.",
            "dim",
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


def zone_clear(args: argparse.Namespace):
    """Clear a zone override in exactly one scope.

    Default: the current project's entry only. ``--global``: one explicit or
    legacy global entry. A valid value applies to every project; a value
    outside the exact zone names is stored globally but ignored by scans and
    ``zone show``. Neither form can reach another project's bucket, and there
    is deliberately no ``--all`` wipe.
    """
    filepath = args.zone_path
    global_scope = bool(getattr(args, "global_scope", False))
    runtime = command_runtime(args)
    config = runtime.config

    candidates = _zone_target_candidates(filepath)
    view = _operator_zone_view()
    _refuse_malformed_zone_overrides(view)
    if global_scope:
        _clear_global_override(filepath, config, candidates, view)
        return

    override_key = next((key for _, key in candidates if key in view.project), None)
    if override_key is None:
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
            global_zone = _global_zone_value(view, global_key)
            if global_zone is not None and _is_valid_zone_value(global_zone):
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
            elif global_zone is not None:
                print(
                    colorize(
                        f"  {_invalid_global_sentence(global_key, global_zone, filepath)}",
                        "yellow",
                    )
                )
        return

    _require_operator_scope_target()
    config["needs_rescan"] = True
    save_config_or_exit(config)
    root = get_project_root()
    removal = _remove_zone_override(
        override_key, global_scope=False, project_root=root
    )

    print(f"  Cleared override for {override_key} in this project")
    print(colorize(f"  Project: {canonical_project_key(project_root=root)}", "dim"))
    if removal.remaining_global is not None:
        if _is_valid_zone_value(removal.remaining_global):
            print(
                colorize(
                    f"  Global override '{removal.remaining_global}' remains "
                    "and applies to every project again.",
                    "yellow",
                )
            )
        else:
            print(
                colorize(
                    "  "
                    + _invalid_global_sentence(
                        override_key, removal.remaining_global, filepath
                    ),
                    "yellow",
                )
            )
    else:
        print(colorize("  The file is classified again on the next scan.", "dim"))
    print(
        colorize(
            f"  Removed from the operator config: "
            f"{config_mod.operator_config_path()}",
            "dim",
        )
    )
    _warn_scores_may_be_stale(config)


def zone_adopt(args: argparse.Namespace):
    """Move one valid global (all-project) override into the current project.

    Adoption is a scope decision with cross-project consequences: every other
    project stops inheriting the entry. Moving a finding-removing zone is the
    same lever ``zone set`` pulls, so the same attestation and audit apply. A
    stored value outside the exact zone names is refused: scans ignore it, so
    there is no classification to move.
    """
    filepath = args.zone_path
    resolved, key = _resolve_zone_target(filepath)

    runtime = command_runtime(args)
    config = runtime.config
    _require_operator_scope_target()
    view = _operator_zone_view()
    _refuse_malformed_zone_overrides(view)

    zone_value = _global_zone_value(view, key)
    if zone_value is None:
        raise UsageError(
            f"No global override found for {key} to adopt. Only a global "
            "(all-project) entry can be adopted; `amussis zone set` writes a "
            "project entry."
        )
    if not _is_valid_zone_value(zone_value):
        raise UsageError(
            f"The global entry for {key} is '{zone_value}', which is not a "
            "valid zone; scans and `zone show` ignore it. No override was "
            f"moved or recorded. Remove it with "
            f"`amussis zone clear --global {filepath}`."
        )
    if key in view.project:
        raise UsageError(
            f"This project already has a zone override for {key} "
            f"('{view.project[key]}'); run `amussis zone clear {filepath}` "
            "first, then adopt."
        )

    preflight_gated = zone_value in FINDING_REMOVING_ZONE_VALUES
    attestation = _zone_attestation(
        args,
        zone_value,
        "Adopting global",
        require=preflight_gated,
    )

    root = get_project_root()
    project_key = canonical_project_key(project_root=root)
    affected = _open_issue_count(runtime.state, key, resolved)

    if attestation is not None:
        record_attested_lever(
            runtime.state_path,
            command="zone adopt",
            subject=key,
            attestation=attestation,
            affected=affected,
        )
    defer_marker = not preflight_gated and attestation is None
    if not defer_marker:
        config["needs_rescan"] = True
        save_config_or_exit(config)

    adopted: list[str | None] = [None]

    def _transform(raw: Any) -> dict:
        before = read_zone_overrides(raw, project_root=root)
        actual = _global_zone_value(before, key)
        adopted[0] = actual
        if actual is not None and not _is_valid_zone_value(actual):
            raise UsageError(
                f"Could not adopt {key}: the global entry changed to "
                f"'{actual}', which is not a valid zone; scans and "
                "`zone show` ignore it. No override was moved. Remove it with "
                f"`amussis zone clear --global {filepath}`."
            )
        actual_gated = actual is not None and actual in FINDING_REMOVING_ZONE_VALUES
        if actual_gated and attestation is None:
            show_attestation_requirement(
                "Zone",
                None,
                ATTEST_EXAMPLE,
                required_phrases=JUDGMENT_ATTESTATION_PHRASES,
                any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
            )
            raise UsageError(
                f"Could not adopt {key}: the global override changed to "
                f"'{actual}' while this command was running, and adopting it "
                "removes findings. No override was moved or recorded; rerun "
                "with a valid --attest so the adoption is attested and "
                "audited."
            )
        document = adopt_zone_override(raw, key, project_root=root)
        if defer_marker:
            config["needs_rescan"] = True
            save_config_or_exit(config)
        return document

    try:
        _mutate_zone_overrides(_transform)
    except ZoneOverrideConflictError as exc:
        raise UsageError(
            f"Could not adopt {key}: {exc}. No override was moved; the "
            "operator config changed while this command was running. Rerun it."
        ) from exc
    except ZoneOverrideNotFoundError as exc:
        raise UsageError(
            f"Could not adopt {key}: {exc}. No override was moved; the "
            "operator config changed while this command was running. Rerun it."
        ) from exc

    print(
        f"  Adopted global override for {key} → {adopted[0] or zone_value} "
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
    print(
        colorize(
            f"  Recorded in the operator config: "
            f"{config_mod.operator_config_path()}",
            "dim",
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


def _zone_attestation(
    args: argparse.Namespace,
    zone_value: str,
    verb: str,
    *,
    require: bool,
) -> str | None:
    """Validate a supplied attestation; require one when *require* is true.

    ``zone adopt`` calls this with ``require=False`` for an ungated pre-flight
    value but still validates a supplied attestation: the locked value can
    differ, and if it turns out finding-removing the transform must have a
    valid statement to record before the move.
    """
    attestation = getattr(args, "attest", None)
    if not require and not attestation:
        return None
    if validate_attestation(
        attestation,
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    ):
        return attestation
    show_attestation_requirement(
        "Zone",
        attestation,
        ATTEST_EXAMPLE,
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    )
    if not require:
        raise UsageError(
            "The supplied --attest value is not valid; no zone override was "
            "adopted."
        )
    raise UsageError(
        f"{verb} zone '{zone_value}' requires a valid attestation: it "
        f"{_zone_effect_summary(zone_value)}."
    )


def _require_zone_attestation(args: argparse.Namespace, zone_value: str, verb: str) -> str | None:
    """Require a valid attestation for a known finding-removing zone.

    ``zone set`` uses this directly. ``zone adopt`` validates its pre-flight
    value with ``_zone_attestation`` because the value read under the operator
    lock is the one that actually moves and is re-gated there.
    """
    if zone_value not in FINDING_REMOVING_ZONE_VALUES:
        return None
    return _zone_attestation(args, zone_value, verb, require=True)


def _clear_global_override(
    filepath: str,
    config: dict,
    candidates: list[tuple[Path, str]],
    view: ZoneOverrideView,
) -> None:
    """Remove one global entry and disclose its reach, or that it was ignored."""
    global_key = next(
        (
            key
            for _, key in candidates
            if key in view.global_ or key in view.legacy
        ),
        None,
    )
    if global_key is None:
        existing = next((c for c, _ in candidates if c.exists()), None)
        if existing is None:
            raise UsageError(
                f"No global zone override for {filepath}, and no such file in "
                "the project."
            )
        if not existing.is_file():
            raise UsageError(
                f"Zone overrides apply to single files; {filepath} is a "
                "directory."
            )
        print(
            colorize(
                f"  No global override found for {candidates[0][1]}",
                "yellow",
            )
        )
        return

    _require_operator_scope_target()
    config["needs_rescan"] = True
    save_config_or_exit(config)
    removal = _remove_zone_override(
        global_key, global_scope=True, project_root=get_project_root()
    )

    shadowing_projects = sum(
        1 for bucket in view.other_projects.values() if global_key in bucket
    )
    print(f"  Cleared global override for {global_key} (was {removal.removed_global})")
    if global_key in view.project:
        print(
            colorize(
                f"  This project keeps its own override "
                f"'{view.project[global_key]}'.",
                "dim",
            )
        )
    if _is_valid_zone_value(removal.removed_global):
        print(
            colorize(
                "  This entry applied to ALL projects. "
                f"{_other_project_override_note(shadowing_projects)} Every "
                "project without its own override classifies the file by rules "
                "again.",
                "yellow",
            )
        )
    else:
        print(
            colorize(
                "  This entry was stored globally but ignored by scans and "
                "`zone show`; clearing it does not change any project's "
                f"classification. {_other_project_override_note(shadowing_projects)}",
                "yellow",
            )
        )
    print(
        colorize(
            f"  Removed from the operator config: "
            f"{config_mod.operator_config_path()}",
            "dim",
        )
    )
    _warn_scores_may_be_stale(config)


def _remove_zone_override(
    key: str,
    *,
    global_scope: bool,
    project_root: Path | str | None = None,
) -> ZoneOverrideRemoval:
    """Remove one entry from exactly one scope and return what changed."""
    removal: ZoneOverrideRemoval | None = None

    def _transform(raw: Any) -> dict:
        nonlocal removal
        removal = remove_zone_override(
            raw,
            key,
            project_root=project_root,
            global_scope=global_scope,
        )
        return removal.document

    try:
        _mutate_zone_overrides(_transform)
    except ZoneOverrideNotFoundError as exc:
        raise UsageError(
            f"{exc}. No override was removed; the override list changed while "
            "this command was running. Rerun it."
        ) from exc
    if removal is None:  # pragma: no cover - the transform always runs
        raise CommandError("could not remove the zone override")
    return removal


def _mutate_zone_overrides(transform: Callable[[Any], dict]) -> None:
    """Replace ``zone_overrides`` with ``transform``'s result under the lock.

    ``mutate_operator_config`` reloads the authoritative document while the
    sidecar lock is held, so a concurrent write to another project's bucket
    survives this one. The transform runs before the operator document is
    saved: an unknown or malformed envelope raises there, so the operator
    document is not rewritten, and that refusal is a usage error naming the
    file the operator can repair -- not a crash and not a silent wipe.

    A transform may also defer a write until it has validated the value that
    decides it: ``zone adopt`` writes its ``needs_rescan`` marker inside the
    lock when the pre-flight value was ungated with no attestation, after the
    locked value passes the gate. Such a write must finish before the
    transform returns so it precedes the operator save. The audit and marker
    for a known-gated adopt stay outside the lock, preserving the record of an
    attested attempt that a failed lock acquisition would otherwise lose.
    """
    def _apply(document: dict) -> None:
        document["zone_overrides"] = transform(document.get("zone_overrides"))

    try:
        config_mod.mutate_operator_config(_apply)
    except ZoneOverrideFormatError as exc:
        raise UsageError(
            "Refusing to change zone overrides: the operator config at "
            f"{config_mod.operator_config_path()} has an unknown or malformed "
            f"'zone_overrides' envelope ({exc}). Repair the file by hand, "
            "then rerun; rewriting it would discard operator data."
        ) from exc
    except config_mod.OperatorConfigInTreeError as exc:
        raise UsageError(f"could not write operator config: {exc}") from exc
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc


def _refuse_malformed_zone_overrides(view: ZoneOverrideView) -> None:
    """Refuse a write that would rewrite data the reader cannot parse.

    Strict writes exist so a malformed envelope is repaired by a human, not
    silently replaced by the next ``zone set``. Reads stay permissive and
    disclose what they skipped; writes stop here, before the audit entry, the
    staleness marker, or the lever.
    """
    if not view.malformed:
        return
    details = "; ".join(
        f"{location}: {reason}"
        for location, reason in sorted(view.malformed.items())[:3]
    )
    raise UsageError(
        "Refusing to change zone overrides: the operator config at "
        f"{config_mod.operator_config_path()} has "
        f"{len(view.malformed)} malformed 'zone_overrides' entry(s) "
        f"({details}). Repair the file by hand, then rerun; rewriting it "
        "would discard operator data."
    )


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
