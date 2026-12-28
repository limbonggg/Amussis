"""Operator-config write path for the zone mutations.

Every zone override lands in the operator config, never in the scanned
repository: the locked transform, the malformed-envelope and in-tree refusals,
the scope-aware removal, and the attestation gate that guards a
finding-removing zone. The verbs stay in ``mutate.py`` and call into here.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.attestation import (
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.operator_config import (
    translate_operator_config_error,
)
from amussis.app.commands.helpers.state_persistence import save_config_or_exit
from amussis.base import config as config_mod
from amussis.base.config import ConfigView
from amussis.base.config.zone_scope import (
    ZoneOverrideFormatError,
    ZoneOverrideNotFoundError,
    ZoneOverrideRemoval,
    ZoneOverrideView,
    remove_zone_override,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError, LockTimeoutError, UsageError
from amussis.base.output.terminal import colorize
from amussis.engine.contracts.zones import FINDING_REMOVING_ZONE_VALUES

from .common import (
    _is_valid_zone_value,
    _other_project_override_note,
    _warn_scores_may_be_stale,
    _zone_effect_summary,
)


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
    if validate_attestation(attestation):
        return attestation
    show_attestation_requirement("Zone")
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


def _find_global_override_key(
    candidates: list[tuple[Path, str]], view: ZoneOverrideView
) -> str | None:
    return next(
        (
            key
            for _, key in candidates
            if key in view.global_ or key in view.legacy
        ),
        None,
    )


def _report_missing_global_override(
    filepath: str, candidates: list[tuple[Path, str]]
) -> None:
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


def _print_global_override_details(
    global_key: str,
    view: ZoneOverrideView,
    removal: ZoneOverrideRemoval,
    shadowing_projects: int,
) -> None:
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


def _clear_global_override(
    filepath: str,
    config: dict,
    candidates: list[tuple[Path, str]],
    view: ZoneOverrideView,
) -> None:
    """Remove one global entry and disclose its reach, or that it was ignored."""
    global_key = _find_global_override_key(candidates, view)
    if global_key is None:
        _report_missing_global_override(filepath, candidates)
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
    _print_global_override_details(global_key, view, removal, shadowing_projects)
    print(
        colorize(
            f"  Removed from the operator config: "
            f"{config_mod.operator_config_path()}",
            "dim",
        )
    )
    _warn_scores_may_be_stale(ConfigView.from_mapping(config))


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
        with translate_operator_config_error():
            config_mod.mutate_operator_config(_apply)
    except ZoneOverrideFormatError as exc:
        raise UsageError(
            "Refusing to change zone overrides: the operator config at "
            f"{config_mod.operator_config_path()} has an unknown or malformed "
            f"'zone_overrides' envelope ({exc}). Repair the file by hand, "
            "then rerun; rewriting it would discard operator data."
        ) from exc
    except LockTimeoutError:
        raise  # taxonomy: lock contention keeps exit 3 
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
    with translate_operator_config_error():
        config_mod.require_out_of_tree_operator_config()
