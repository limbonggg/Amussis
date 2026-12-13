"""Suppress command handler — permanently silence issues matching a pattern."""

from __future__ import annotations

import argparse
from typing import cast

from pathlib import Path

from amussis import state as state_mod
from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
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
from amussis.engine.work_queue import ATTEST_EXAMPLE
from amussis.state_ops import (
    issue_suppression_fingerprint,
    matched_ignore_pattern,
)
from amussis.state_io import utc_now, work_items_of
import amussis.intelligence.narrative.core as narrative_mod
from amussis.state_io import get_state_file


def cmd_suppress(args: argparse.Namespace) -> None:
    """Suppress issues matching a pattern."""
    attestation = getattr(args, "attest", None)
    if not validate_attestation(
        attestation,
        required_phrases=JUDGMENT_ATTESTATION_PHRASES,
        any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
    ):
        show_attestation_requirement(
            "Suppress",
            attestation,
            ATTEST_EXAMPLE,
            required_phrases=JUDGMENT_ATTESTATION_PHRASES,
            any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
        )
        raise UsageError("Suppress requires a valid attestation.")

    runtime = command_runtime(args)
    state_file = runtime.state_path
    state = runtime.state

    with translate_operator_config_error():
        config_mod.require_out_of_tree_operator_config()

    fingerprints = [
        issue_suppression_fingerprint(issue)
        for issue_id, issue in work_items_of(state).items()
        if isinstance(issue, dict)
        and matched_ignore_pattern(issue_id, issue.get("file", ""), [args.pattern])
    ]

    def _apply_suppression(
        current: state_mod.StateModel,
    ) -> tuple[object, int, state_mod.StateModel]:
        prev_snapshot = state_mod.score_snapshot(current)
        removed_now = state_mod.remove_ignored_issues(current, args.pattern)
        current.setdefault("attestation_log", []).append(
            {
                "timestamp": utc_now(),
                "scan_at": last_scan_for_lang(current) or None,
                "command": "suppress",
                "pattern": args.pattern,
                "attestation": attestation,
                "affected": removed_now,
            }
        )
        return prev_snapshot, removed_now, current

    config = runtime.config
    config["needs_rescan"] = True
    save_config_or_exit(config)

    resolved_state_file = (
        state_file if isinstance(state_file, Path) else get_state_file()
    )
    if resolved_state_file.exists():
        prev, removed, state = mutate_state_or_exit(
            _apply_suppression, resolved_state_file
        )
    else:
        record_attested_lever(
            resolved_state_file,
            command="suppress",
            subject=args.pattern,
            attestation=attestation or "",
            affected=0,
        )
        prev = state_mod.score_snapshot(state)
        removed = 0

    def _apply_ignore(current: dict) -> None:
        config_mod.add_ignore_pattern(current, args.pattern)
        if "::" in args.pattern and "*" not in args.pattern and fingerprints:
            config_mod.set_ignore_metadata(
                current,
                args.pattern,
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

    print(colorize(f"Added suppress pattern: {args.pattern}", "green"))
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
    show_score_with_plan_context(cast(dict, state), prev)

    lang = resolve_lang(args)
    lang_name = lang.name if lang else None
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(lang=lang_name, command="suppress"),
    )
    scores = state_mod.score_snapshot(state)
    write_query(
        {
            "command": "suppress",
            "pattern": args.pattern,
            "removed": removed,
            "overall_score": scores.overall,
            "objective_score": scores.objective,
            "strict_score": scores.strict,
            "verified_strict_score": scores.verified,
            "attestation": attestation,
            "narrative": narrative,
        }
    )


__all__ = ["cmd_suppress"]
