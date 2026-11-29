"""Skip and unskip command handlers for plan overrides."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import cast

from amussis import state as state_mod
from amussis.app.commands.helpers.attestation import (
    show_attestation_requirement,
    validate_attestation,
)
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.app.commands.helpers.transition_messages import emit_transition_message
from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns
from amussis.base.attestation import keyword_match_spans, phrase_present
from amussis.base.coercions import coerce_mapping
from amussis.base.config import target_strict_for_state
from amussis.base.exception_sets import (
    EXIT_USAGE,
    CommandError,
    PlanGateBlockedError,
    UsageError,
)
from amussis.base.output.terminal import colorize
from amussis.base.output.user_message import print_user_message
from amussis.engine._state.schema import work_items_of
from amussis.state_io import StateModel
from amussis.engine._plan.refresh_lifecycle import (
    invalidate_postflight_scan,
)
from amussis.engine._plan.sync import reconcile_plan
from amussis.engine.plan_ops import (
    SKIP_KIND_LABELS,
    append_log_entry,
    backlog_items,
    skip_items,
    skip_kind_from_flags,
    skip_kind_requires_attestation,
    skip_kind_requires_note,
    skip_kind_state_status,
    unskip_items,
)
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.engine.plan_state import (
    PlanModel,
    load_plan,
)

from .io import (
    _plan_file_for_state,
    plan_state_transaction,
)

logger = logging.getLogger(__name__)

_BULK_SKIP_THRESHOLD = 5
_TRIAGE_SKIP_ATTESTATION_PHRASES = ("not gaming",)
_TRIAGE_SKIP_ATTESTATION_ALTERNATIVES = (("reviewed", "i have actually"),)
_TRIAGE_SKIP_ATTEST_EXAMPLE = (
    "I have reviewed this triage skip against the code and I am not gaming "
    "the score by suppressing a real defect."
)
#: Phrases a *temporary* skip must carry in ``--attest`` once the caller has
#: passed ``--confirm``. Compared normalized -- lowercased, whitespace-collapsed
#: -- so the check is on the words and not on the casing the shell preserved.
#: ``plan skip --help`` quotes these same phrases in its requirements list; keep
#: the two in step. The help used to advertise only the >5-items rule while
#: enforcement also demanded ``--reason`` plus this attestation, so every
#: ``--confirm`` invocation the help promised was refused with a requirement
#: found nowhere in the documentation.
_TEMPORARY_SKIP_ATTESTATION_PHRASES = ("i have actually reflected", "not deferring")
_TEMPORARY_SKIP_ATTEST_EXAMPLE = (
    "I have actually reflected and I am not deferring this for lazy reasons."
)


def _validate_skip_requirements(
    *,
    kind: str,
    attestation: str | None,
    note: str | None,
) -> bool:
    if not skip_kind_requires_attestation(kind):
        return True
    if not validate_attestation(
        attestation,
        required_phrases=_TRIAGE_SKIP_ATTESTATION_PHRASES,
        any_of_phrases=_TRIAGE_SKIP_ATTESTATION_ALTERNATIVES,
    ):
        show_attestation_requirement(
            "Permanent skip" if kind == "permanent" else "False positive",
            attestation,
            _TRIAGE_SKIP_ATTEST_EXAMPLE,
            required_phrases=_TRIAGE_SKIP_ATTESTATION_PHRASES,
            any_of_phrases=_TRIAGE_SKIP_ATTESTATION_ALTERNATIVES,
        )
        return False
    if skip_kind_requires_note(kind) and not note:
        print(
            colorize(
                "  --permanent requires --note to explain the decision.", "yellow"
            ),
            file=sys.stderr,
        )
        return False
    return True


def _apply_state_skip_resolution(
    *,
    kind: str,
    state: StateModel,
    issue_ids: list[str],
    note: str | None,
    attestation: str | None,
) -> None:
    """Write the state-layer status for a skip kind onto ``state``."""
    status = skip_kind_state_status(kind)
    if status is None:
        return
    state_mod.resolve_issue_ids(
        state,
        issue_ids,
        status,
        note or "",
        attestation=attestation,
    )


def _validate_temporary_skip_confirmation(
    *,
    confirm: bool,
    kind: str,
    reason: str | None,
    attestation: str | None,
) -> None:
    """Reject an unconfirmed temporary skip by raising, never by returning.

    These two refusals used to ``return False`` into ``return``, so a plain
    ``plan skip <pat> --confirm`` without ``--reason`` exited **0** with the
    refusal on stdout: the caller believed the item was deferred, the item
    stayed open, and the attestation gate was defeated in the only sense that
    matters to an agent. A refusal is not an answer — it raises (PLAN-D §3.4),
    exactly as the zero-match refusal a few lines below already does.
    """
    if not confirm or kind != "temporary":
        return
    if not reason:
        # Name the whole coupling, not just the first missing half. The refusal
        # used to mention only ``--reason``, so the caller added it and walked
        # straight into a second refusal for the attestation -- two round trips
        # to learn one rule.
        raise CommandError(
            "--confirm on a temporary skip requires both --reason and --attest.\n"
            f'  --reason "why this is being deferred"\n'
            f"  --attest {_TEMPORARY_SKIP_ATTEST_EXAMPLE!r}",
            exit_code=EXIT_USAGE,
            details={
                "kind": kind,
                "required_flags": ["--reason", "--attest"],
                "attestation_phrases": list(_TEMPORARY_SKIP_ATTESTATION_PHRASES),
            },
        )
    normalized_attest = " ".join((attestation or "").strip().lower().split())
    occupied = frozenset(
        index
        for phrase in _TEMPORARY_SKIP_ATTESTATION_PHRASES
        for start, end in keyword_match_spans(phrase, normalized_attest)
        for index in range(start, end)
    )
    missing = [
        phrase
        for phrase in _TEMPORARY_SKIP_ATTESTATION_PHRASES
        if not phrase_present(phrase, normalized_attest, occupied)
    ]
    if not missing:
        return
    raise CommandError(
        "Deferring items requires you to confirm you've thought this through. "
        f'Add: --attest "{_TEMPORARY_SKIP_ATTEST_EXAMPLE}"',
        exit_code=EXIT_USAGE,
        details={
            "kind": kind,
            "required_flags": ["--attest"],
            "missing_phrases": missing,
            "attestation_phrases": list(_TEMPORARY_SKIP_ATTESTATION_PHRASES),
        },
    )


def _validate_review_after(review_after: int | None) -> None:
    """Refuse a non-positive re-surface bound as bad input (exit 2).

    ``plan skip --review-after 0`` and ``--review-after -3`` used to be accepted
    and written into the skip record, where expiry is a single comparison,
    ``current_scan_count >= skipped_at_scan + review_after`` (see
    ``engine/_plan/operations/skip.py::resurface_stale_skips``). Zero and every
    negative therefore put the threshold *in the past*: the item resurfaces on
    the very next reconciliation, so the skip defers nothing at all while the
    command prints "Skipped N item(s)" and exits 0. Worse, the footer is guarded
    by a truthy check, so ``0`` prints no re-surface line at all and ``-3``
    prints "Will re-surface after -3 scan(s)". Either way the caller is told the
    work was deferred for N scans, and it was not.

    Enforced on the handler rather than in the parser so every caller of the
    skip path is covered, including a future verb that reaches ``skip_items``
    directly.
    """
    if review_after is None or review_after >= 1:
        return
    raise UsageError(
        f"--review-after must be at least 1 (got {review_after}).\n"
        "  Pass the number of scans to defer by, e.g. --review-after 3. "
        "A zero or negative bound expires the skip on the next reconciliation, "
        "so nothing is actually deferred."
    )


def _warn_or_block_bulk_skip(issue_ids: list[str], *, confirm: bool) -> None:
    if len(issue_ids) <= _BULK_SKIP_THRESHOLD:
        return
    print(
        colorize(
            f"  Bulk skip: {len(issue_ids)} items will be removed from the active queue.",
            "yellow",
        ),
        file=sys.stderr,
    )
    if confirm:
        return
    raise CommandError(
        f"Skipping {len(issue_ids)} items requires --confirm. "
        "Review the items first, or skip individually.",
        exit_code=EXIT_USAGE,
    )


def _save_skip_plan_state(
    *,
    mutate,
    plan_file: Path | None,
    state_file: Path | None,
):
    """Persist a skip-family mutation under the state+plan locks."""
    return plan_state_transaction(
        mutate,
        state_path=state_file,
        plan_path=plan_file,
    )


def cmd_plan_skip(args: argparse.Namespace) -> None:
    """Skip issues — unified command for temporary/permanent/false-positive."""
    runtime = command_runtime(args)
    state = runtime.state
    require_issue_inventory(state)

    patterns: list[str] = getattr(args, "patterns", [])
    reason: str | None = getattr(args, "reason", None)
    review_after: int | None = getattr(args, "review_after", None)
    permanent: bool = getattr(args, "permanent", False)
    false_positive: bool = getattr(args, "false_positive", False)
    note: str | None = getattr(args, "note", None)
    attestation: str | None = getattr(args, "attest", None)

    kind = skip_kind_from_flags(permanent=permanent, false_positive=false_positive)

    _validate_review_after(review_after)
    _validate_temporary_skip_confirmation(
        confirm=bool(getattr(args, "confirm", False)),
        kind=kind,
        reason=reason,
        attestation=attestation,
    )
    if not _validate_skip_requirements(kind=kind, attestation=attestation, note=note):
        raise CommandError(
            "Invalid plan skip attestation or note.",
            exit_code=2,
        )

    state_file = runtime.state_path
    plan_file = _plan_file_for_state(state_file)
    plan = load_plan(plan_file)
    issue_ids = resolve_ids_from_patterns(state, patterns, plan=plan)
    # Cluster membership can retain resolved history even though normal issue
    # patterns target open work. Never overwrite completed fixes with a skip.
    inventory = work_items_of(state) or coerce_mapping(state.get("issues"))
    issue_ids = [issue_id for issue_id in issue_ids
                 if inventory.get(issue_id, {}).get("status") not in {"fixed", "auto_resolved"}]
    if not issue_ids:
        # Fail loudly (#674): a zero-match skip is indistinguishable from a
        # successful skip at exit 0, so scripting a triage stage can silently
        # drop coverage. Callers relying on `set -e` need the nonzero exit.
        raise CommandError(
            "No matching issues found for pattern(s): "
            + ", ".join(patterns) +
            ". Nothing was skipped.",
            # The caller's pattern matched nothing: fix the pattern, not the tool
            # (PLAN-D §3.4).
            exit_code=EXIT_USAGE,
        )
    try:
        protected_set = require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        # A gate refusal, not a success: exit 3 with the recovery detail in
        # the exception message. Printing to stdout and returning exited 0,
        # indistinguishable from a real skip.
        raise PlanGateBlockedError(
            "Cannot skip protected review item(s): "
            f"{protection_refusal_detail(exc.detail)}"
        ) from exc
    protected_ids = sorted(set(issue_ids) & protected_set)
    if protected_ids:
        raise PlanGateBlockedError(
            "Cannot skip protected review item(s): " + ", ".join(protected_ids)
        )

    _warn_or_block_bulk_skip(issue_ids, confirm=bool(getattr(args, "confirm", False)))

    def _apply_skip(state: StateModel, plan: PlanModel) -> tuple[int, str | None]:
        _apply_state_skip_resolution(
            kind=kind,
            state=state,
            issue_ids=issue_ids,
            note=note,
            attestation=attestation,
        )
        count = skip_items(
            plan,
            issue_ids,
            kind=kind,
            reason=reason,
            note=note,
            attestation=attestation,
            review_after=review_after,
            scan_count=int(state.get("scan_count", 0) or 0),
        )
        append_log_entry(
            plan,
            "skip",
            issue_ids=issue_ids,
            actor="user",
            note=note,
            detail={"kind": kind, "reason": reason},
        )
        phase: str | None = None
        if invalidate_postflight_scan(plan, issue_ids=issue_ids, state=cast(dict, state)):
            result = reconcile_plan(
                plan,
                state,
                target_strict=target_strict_for_state(state),
            )
            if result.lifecycle_phase_changed:
                phase = result.lifecycle_phase
        return count, phase

    count, transition_phase = _save_skip_plan_state(
        mutate=_apply_skip,
        plan_file=plan_file,
        state_file=state_file,
    )

    print(colorize(f"  {SKIP_KIND_LABELS[kind]} {count} item(s).", "green"))
    if review_after:
        print(colorize(f"  Will re-surface after {review_after} scan(s).", "dim"))
    if kind == "temporary":
        print(
            colorize(
                "  If you're actually not going to fix these, use "
                "`amussis plan skip <patterns> --permanent` instead to wontfix them.",
                "dim",
            )
        )
    print_user_message(
        "Hey — if skipping was the right call, just continue with"
        " what you were doing. If you think a broader re-triage is"
        " needed, use `amussis plan triage`. Run `amussis"
        " plan --help` to see all available plan tools. Otherwise"
        " no need to reply, just keep going."
    )
    if transition_phase:
        emit_transition_message(transition_phase)


def cmd_plan_unskip(args: argparse.Namespace) -> None:
    """Unskip issues — bring back to queue."""
    runtime = command_runtime(args)
    state = runtime.state
    require_issue_inventory(state)

    patterns: list[str] = getattr(args, "patterns", [])

    state_file = runtime.state_path
    plan_file = _plan_file_for_state(state_file)
    plan = load_plan(plan_file)
    issue_ids = resolve_ids_from_patterns(
        state, patterns, plan=plan, status_filter="all"
    )
    if not issue_ids:
        raise CommandError(
            "No matching issues found for pattern(s): "
            + ", ".join(patterns)
            + ". Nothing was unskipped.",
            exit_code=EXIT_USAGE,
        )

    include_protected = bool(getattr(args, "force", False))

    def _apply_unskip(
        state: StateModel,
        plan: PlanModel,
    ) -> tuple[int, list[str], list[str], list[str], str | None]:
        count, need_reopen, protected_kept = unskip_items(
            plan,
            issue_ids,
            include_protected=include_protected,
        )
        unskipped_ids = [fid for fid in issue_ids if fid not in protected_kept]
        append_log_entry(
            plan,
            "unskip",
            issue_ids=unskipped_ids,
            actor="user",
            detail={"need_reopen": need_reopen},
        )
        reopened: list[str] = []
        if need_reopen:
            reopened = state_mod.resolve_issue_ids(state, need_reopen, "open")
        phase: str | None = None
        if invalidate_postflight_scan(plan, issue_ids=unskipped_ids, state=cast(dict, state)):
            result = reconcile_plan(
                plan,
                state,
                target_strict=target_strict_for_state(state),
            )
            if result.lifecycle_phase_changed:
                phase = result.lifecycle_phase
        return count, need_reopen, protected_kept, reopened, phase

    (
        count,
        need_reopen,
        protected_kept,
        reopened,
        transition_phase,
    ) = _save_skip_plan_state(
        mutate=_apply_unskip,
        plan_file=plan_file,
        state_file=state_file,
    )

    if need_reopen:
        print(colorize(f"  Reopened {len(reopened)} issue(s) in state.", "dim"))

    print(colorize(f"  Unskipped {count} item(s) — back in queue.", "green"))
    if protected_kept:
        print(
            colorize(
                f"  Kept {len(protected_kept)} protected skip(s) "
                f"(permanent/false_positive with notes). Use --force to override.",
                "yellow",
            )
        )
    if transition_phase:
        emit_transition_message(transition_phase)


def cmd_plan_backlog(args: argparse.Namespace) -> None:
    """Move deferred items to backlog — remove from plan tracking entirely."""
    runtime = command_runtime(args)
    state = runtime.state
    require_issue_inventory(state)

    patterns: list[str] = getattr(args, "patterns", [])

    state_file = runtime.state_path
    plan_file = _plan_file_for_state(state_file)
    plan = load_plan(plan_file)
    issue_ids = resolve_ids_from_patterns(
        state, patterns, plan=plan, status_filter="all"
    )
    if not issue_ids:
        raise CommandError(
            "No matching issues found for pattern(s): "
            + ", ".join(patterns) + ". Nothing was moved to the backlog.",
            exit_code=EXIT_USAGE,
        )

    removed = backlog_items(plan, issue_ids)
    if not removed:
        raise CommandError(
            "No matching deferred items found for pattern(s): "
            + ", ".join(patterns) + ". Nothing was moved to the backlog.",
            exit_code=EXIT_USAGE,
        )

    def _apply_backlog(
        state: StateModel,
        plan: PlanModel,
    ) -> tuple[list[str], list[str], str | None]:
        removed = backlog_items(plan, issue_ids)
        # Reopen issues whose state status was set by the skip (deferred/triaged_out)
        # so they don't get stranded with a non-open status while untracked by plan.
        _BACKLOG_REOPEN_STATUSES = {"deferred", "triaged_out"}
        issues = work_items_of(state)
        reopen_ids = [
            fid
            for fid in removed
            if issues.get(fid, {}).get("status") in _BACKLOG_REOPEN_STATUSES
        ]
        if reopen_ids:
            state_mod.resolve_issue_ids(state, reopen_ids, "open")

        append_log_entry(
            plan,
            "backlog",
            issue_ids=removed,
            actor="user",
        )
        phase: str | None = None
        if invalidate_postflight_scan(plan, issue_ids=removed, state=cast(dict, state)):
            result = reconcile_plan(
                plan,
                state,
                target_strict=target_strict_for_state(state),
            )
            if result.lifecycle_phase_changed:
                phase = result.lifecycle_phase
        return removed, reopen_ids, phase

    removed, reopen_ids, transition_phase = _save_skip_plan_state(
        mutate=_apply_backlog,
        plan_file=plan_file,
        state_file=state_file,
    )

    print(colorize(f"  Moved {len(removed)} item(s) to backlog.", "green"))
    if reopen_ids:
        print(
            colorize(
                f"  Reopened {len(reopen_ids)} deferred/triaged-out issue(s) in state.",
                "dim",
            )
        )
    if transition_phase:
        emit_transition_message(transition_phase)


__all__ = [
    "_apply_state_skip_resolution",
    "_validate_skip_requirements",
    "cmd_plan_backlog",
    "cmd_plan_skip",
    "cmd_plan_unskip",
]
