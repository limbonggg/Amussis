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
from amussis.app.commands.helpers.state_persistence import (
    mutate_state_or_exit,
    save_config_or_exit,
)
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.base import config as config_mod
from amussis.base.exception_sets import CommandError, UsageError
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_config_staleness
from amussis.engine._work_queue.core import ATTEST_EXAMPLE
from amussis.engine._state.filtering import (
    issue_suppression_fingerprint,
    matched_ignore_pattern,
)
from amussis.engine._state.schema import utc_now, work_items_of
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

    # The write destination is checked before the prune, the audit row or the
    # marker: the pattern is operator-scoped now, so a target the repository
    # controls would refuse *after* those landed (D-9c). Same pre-flight as
    # ``exclude``, whose latitude lever this one is.
    try:
        config_mod.require_out_of_tree_operator_config()
    except config_mod.OperatorConfigInTreeError as exc:
        raise UsageError(f"could not write operator config: {exc}") from exc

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
                # Wall-clock, not ``last_scan``: that value is
                # repository-controlled state, and an audit row must carry a
                # time the scanned tree cannot choose.
                "scan_at": current.get("last_scan"),
                "command": "suppress",
                "pattern": args.pattern,
                "attestation": attestation,
                "affected": removed_now,
            }
        )
        return prev_snapshot, removed_now, current

    # Disclosure lands before the score move, lever after: the marker is a
    # separate write from the pattern, so a failure on either side of the
    # state transaction errs toward "these scores may be stale" — the safe
    # direction the exit-taxonomy pins state outright. Writing both config
    # writes after the mutate (as the first audit->lever fix did) made
    # suppress the one lever whose persisted prune could lose its marker.
    config = runtime.config
    config["needs_rescan"] = True
    save_config_or_exit(config)

    # ``None`` is the "resolve the default" sentinel, not "no file": the
    # mutator would fall back to ``_default_state_file()`` and *create* a
    # ``state.json`` carrying nothing but the audit row — flipping every
    # "no scans yet" existence check and stamping a null ``last_scan`` on a
    # human attestation. Mutate only a document that exists; when none does,
    # the canonical recorder surfaces the unrecorded attestation instead.
    resolved_state_file = (
        state_file if isinstance(state_file, Path) else get_state_file()
    )
    if resolved_state_file.exists():
        prev, removed, state = mutate_state_or_exit(
            _apply_suppression, resolved_state_file
        )
    else:
        # The ignore pattern lands below and applies on the next scan; only
        # the audit row has nowhere to attach.
        record_attested_lever(
            resolved_state_file,
            command="suppress",
            subject=args.pattern,
            attestation=attestation or "",
            affected=0,
        )
        prev = state_mod.score_snapshot(state)
        removed = 0

    # The lever itself, after the audit row (or its never-silent notice).
    # ``ignore`` and ``ignore_metadata`` are operator-scoped: a repository that
    # ships a pattern suppresses its own findings with no attestation, so the
    # pattern is written outside the scanned tree and ``save_config`` above
    # persisted only the staleness marker. The authoritative document is
    # reloaded inside the mutator, so a concurrent ``suppress``/``config set``
    # cannot be clobbered.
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
        config_mod.mutate_operator_config(_apply_ignore)
    except config_mod.OperatorConfigInTreeError as exc:
        # Operator-fixable by repointing the env var: usage (2), not failure (1).
        raise UsageError(f"could not write operator config: {exc}") from exc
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
