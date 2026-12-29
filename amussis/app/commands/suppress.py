"""Suppress command handler — permanently silence issues matching a pattern."""

from __future__ import annotations

import argparse
from typing import cast

from pathlib import Path

from amussis import state as state_mod
from amussis.app.commands.helpers.attestation import (
    record_attested_lever,
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.operator_config import (
    translate_operator_config_error,
)
from amussis.app.commands.helpers.state_persistence import (
    mutate_state_or_exit,
    save_config_or_exit,
)
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.base import config as config_mod
from amussis.base.exception_sets import CommandError, LockTimeoutError, UsageError
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_config_staleness
from amussis.engine.contracts.state_reads import last_scan_for_lang
from amussis.state_ops import (
    issue_suppression_fingerprint,
    matched_ignore_pattern,
)
from amussis.state_io import utc_now, work_items_of
from amussis.state_score_snapshot import measured_score_snapshot
import amussis.intelligence.narrative.core as narrative_mod
from amussis.state_io import get_state_file


def _suppression_fingerprints(
    state: state_mod.StateModel, pattern: str
) -> list[str]:
    fingerprints: list[str] = []
    for issue_id, issue in work_items_of(state).items():
        if not isinstance(issue, dict):
            continue
        if not matched_ignore_pattern(
            issue_id, issue.get("file", ""), [pattern]
        ):
            continue
        fingerprints.append(issue_suppression_fingerprint(issue))
    return fingerprints


def _apply_suppression_state(
    state: state_mod.StateModel,
    state_file: Path | None,
    *,
    pattern: str,
    attestation: str | None,
) -> tuple[object, int, state_mod.StateModel]:
    resolved_state_file = (
        state_file if isinstance(state_file, Path) else get_state_file()
    )
    if not resolved_state_file.exists():
        record_attested_lever(
            resolved_state_file,
            command="suppress",
            subject=pattern,
            attestation=attestation or "",
            affected=0,
        )
        return state_mod.score_snapshot(state), 0, state

    def _apply_suppression(
        current: state_mod.StateModel,
    ) -> tuple[object, int, state_mod.StateModel]:
        prev_snapshot = state_mod.score_snapshot(current)
        removed_now = state_mod.remove_ignored_issues(current, pattern)
        current.setdefault("attestation_log", []).append(
            {
                "timestamp": utc_now(),
                "scan_at": last_scan_for_lang(current) or None,
                "command": "suppress",
                "pattern": pattern,
                "attestation": attestation,
                "affected": removed_now,
            }
        )
        return prev_snapshot, removed_now, current

    return mutate_state_or_exit(_apply_suppression, resolved_state_file)


def _add_operator_ignore_pattern(pattern: str, fingerprints: list[str]) -> None:
    def _apply_ignore(current: dict) -> None:
        config_mod.add_ignore_pattern(current, pattern)
        if "::" in pattern and "*" not in pattern and fingerprints:
            config_mod.set_ignore_metadata(
                current,
                pattern,
                note="Path-independent suppression fingerprints captured by suppress.",
                added_at=utc_now(),
                fingerprints=fingerprints,
            )

    try:
        with translate_operator_config_error():
            config_mod.mutate_operator_config(_apply_ignore)
    except LockTimeoutError:
        raise  # taxonomy: lock contention keeps exit 3
    except OSError as exc:
        raise CommandError(f"could not save operator config: {exc}") from exc


def _print_suppress_output(pattern: str, removed: int, config: dict) -> None:
    print(colorize(f"Added suppress pattern: {pattern}", "green"))
    print(
        colorize(
            f"  Recorded in the operator config: {config_mod.operator_config_path()}"
            " -- it applies to ALL projects scanned by this user.",
            "yellow",
        )
    )
    if removed:
        print(f"  Removed {removed} matching issues from state.")
    config_warning = check_config_staleness(config)
    if config_warning:
        print(colorize(f"  {config_warning}", "yellow"))


def _write_suppress_query(
    state: state_mod.StateModel,
    *,
    pattern: str,
    removed: int,
    attestation: str | None,
    lang: str | None,
) -> None:
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(lang=lang, command="suppress"),
    )
    # The measured snapshot for the persisted payload: suppress does not
    # re-measure, so a state measured only incompletely must not have its
    # stored placeholders re-asserted into query.json. The prev reads above
    # stay raw — they feed the stored-to-stored delta only.
    scores = measured_score_snapshot(state)
    write_query(
        {
            "command": "suppress",
            "pattern": pattern,
            "removed": removed,
            "overall_score": scores.overall,
            "objective_score": scores.objective,
            "strict_score": scores.strict,
            "verified_strict_score": scores.verified,
            "attestation": attestation,
            "narrative": narrative,
        }
    )


def cmd_suppress(args: argparse.Namespace) -> None:
    """Suppress issues matching a pattern."""
    attestation = getattr(args, "attest", None)
    if not validate_attestation(attestation):
        show_attestation_requirement("Suppress")
        raise UsageError("Suppress requires a valid attestation.")

    runtime = command_runtime(args)
    state = runtime.state

    with translate_operator_config_error():
        config_mod.require_out_of_tree_operator_config()

    fingerprints = _suppression_fingerprints(state, args.pattern)
    config = runtime.config
    config["needs_rescan"] = True
    save_config_or_exit(config)

    prev, removed, state = _apply_suppression_state(
        state,
        runtime.state_path,
        pattern=args.pattern,
        attestation=attestation,
    )
    _add_operator_ignore_pattern(args.pattern, fingerprints)
    _print_suppress_output(args.pattern, removed, config)
    show_score_with_plan_context(cast(dict, state), prev)

    lang = resolve_lang(args)
    _write_suppress_query(
        state,
        pattern=args.pattern,
        removed=removed,
        attestation=attestation,
        lang=lang.name if lang else None,
    )


__all__ = ["cmd_suppress"]
