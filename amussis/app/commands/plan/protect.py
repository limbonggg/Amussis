"""Protect and unprotect review items from automated triage.

``epic_triage_meta.protected_review_issue_ids`` is the user-intent record the
fail-closed triage gate reads. Nothing in the app wrote it before this command,
so the gate guarded a feature reachable only by hand-editing plan.json.

These are *writers*, and a writer reads the record it is replacing rather than
one it trusts. Every other protection site refuses on an unreadable record,
because refusing is what keeps automation away from items it cannot see. A
command whose whole purpose is to establish that record must not inherit that
refusal: ``corrupt -> cannot protect -> hand-edit plan.json -> retry`` is the
deadlock this command exists to remove. So it salvages every entry it can read
from a corrupt record, replaces the record with a well-formed one, and clears
the corruption marker in the same transaction.

Protection is an exclusion from triage, not a disposition: the commands here
never touch state status. ``clear_protected_triage_artifacts`` owns the
boundary between "held" and "touched by automation".
"""

from __future__ import annotations

import argparse
import fnmatch
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import cast

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.app.commands.plan.override.io import plan_state_transaction
from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_ops import append_log_entry
from amussis.engine.plan_state import (
    EpicTriageMeta,
    PlanModel,
    load_plan,
    plan_path_for_state,
)
from amussis.engine.plan_triage import (
    EPIC_TRIAGE_META_CORRUPT_KEY,
    PROTECTED_REVIEW_ISSUE_IDS_KEY,
    REVIEW_PROTECTION_PREFIXES,
    clear_protected_triage_artifacts,
    protection_state,
)
from amussis.state_io import StateModel

_PROTECT = "protect"
_UNPROTECT = "unprotect"

#: Past tense per action: the report names what the user asked for and what
#: therefore did (or did not) happen.
_PAST = {_PROTECT: "protected", _UNPROTECT: "unprotected"}

#: ``protect`` resolves patterns exactly like ``plan skip``: the default open
#: work items. ``unprotect`` must also reach an item the user has since
#: resolved, so it resolves like ``plan unskip``.
_PROTECT_STATUS_FILTER = "open"
_UNPROTECT_STATUS_FILTER = "all"

_Mutator = Callable[[StateModel, PlanModel, list[str]], "_ProtectionChange"]

@dataclass(frozen=True)
class _ProtectionChange:
    """What one invocation did: ``changed`` ids plus what it left alone."""

    changed: list[str]
    unchanged: list[str]
    ignored: list[str]
    #: The record was unreadable and this write replaced it with a valid one.
    repaired: bool = False
    #: Why the record was unreadable, for the repair message.
    detail: str | None = None
    #: Unusable entries the corrupt record held, which no write can preserve.
    dropped: int = 0

@dataclass(frozen=True)
class _Record:
    """The protection record as this command can see it."""

    ids: frozenset[str]
    corrupt: bool
    detail: str | None
    dropped: int
    #: The stored form is not the canonical one this writer produces: a
    #: duplicate, an unsorted list, or a marker a readable record already
    #: supersedes. Rewriting it is a normalization that loses nothing.
    needs_write: bool = False

def _is_review_id(issue_id: str) -> bool:
    """Only ids automated review triage owns can be protected."""
    return issue_id.startswith(REVIEW_PROTECTION_PREFIXES)

def _normalized_ids(issue_ids: Iterable[object]) -> list[str]:
    """Return the ids the reader accepts: non-empty strings, deduplicated, sorted.

    ``protection_state`` calls the whole record corrupt when any entry is
    unusable, so the writer validates its own input rather than trusting a
    pattern resolver's output.
    """
    seen: set[str] = set()
    normalized: list[str] = []
    for raw in issue_ids:
        if not isinstance(raw, str):
            continue
        issue_id = raw.strip()
        if not issue_id or issue_id in seen:
            continue
        seen.add(issue_id)
        normalized.append(issue_id)
    return sorted(normalized)

def _salvage(plan: PlanModel) -> tuple[list[str], int]:
    """Return the entries of a corrupt record that can still be read.

    ``protection_state`` rejects a list holding one unusable entry whole, which
    is right for a gate: a half-reshaped list is evidence of the partial write
    the marker exists to survive. A writer cannot afford that reading — it would
    drop the readable half on the floor — so it keeps every usable entry and
    reports how many it could not represent.
    """
    meta = plan.get("epic_triage_meta")
    if not isinstance(meta, Mapping):
        return [], 0
    raw = meta.get(PROTECTED_REVIEW_ISSUE_IDS_KEY)
    if not isinstance(raw, list):
        return [], 0
    usable = [
        entry for entry in raw if isinstance(entry, str) and entry.strip()
    ]
    # Only unrepresentable entries are dropped; a duplicate is normalized away
    # by ``_normalized_ids`` and loses nothing, so counting it as a loss would
    # report data the user never lost.
    dropped = len(raw) - len(usable)
    return _normalized_ids(usable), dropped

def _stored_form_is_stale(plan: PlanModel, ids: frozenset[str]) -> bool:
    """True when the readable record is not the form this writer would save.

    A duplicated or unsorted list reads fine, so no gate is at risk; it is still
    not what this writer produces, and leaving it keeps the file diff noisy and
    the marker alive forever. A marker alongside a readable record is the same
    case: the reader already ignores it, so only a write can clear it.
    """
    if EPIC_TRIAGE_META_CORRUPT_KEY in plan:
        return True
    meta = plan.get("epic_triage_meta")
    if not isinstance(meta, Mapping):
        return False
    raw = meta.get(PROTECTED_REVIEW_ISSUE_IDS_KEY)
    if not isinstance(raw, list):
        return False
    return raw != _normalized_ids(ids)


def _read_record(plan: PlanModel) -> _Record:
    """Read the record, salvaging what a corrupt one still holds.

    ``protection_state`` is used as a *classifier*, never as a precondition:
    every other protection site refuses on a corrupt record, but a command that
    exists to establish that record has to be able to replace it. Reporting the
    shape is what lets this write say why it rewrote the record.
    """
    state = protection_state(plan)
    if not state.corrupt:
        return _Record(
            state.ids,
            False,
            None,
            0,
            needs_write=_stored_form_is_stale(plan, state.ids),
        )
    salvaged, dropped = _salvage(plan)
    return _Record(frozenset(salvaged), True, state.detail, dropped, needs_write=True)

def _pattern_matches(issue_id: str, pattern: str) -> bool:
    """Match a stored id against one pattern, exactly or as a glob.

    Protection outlives the issue it names: a resolved item leaves state but
    stays held, so a pattern must also reach ids that no longer resolve through
    state or the plan.
    """
    if issue_id == pattern:
        return True
    return "*" in pattern and fnmatch.fnmatch(issue_id, pattern)

def _protection_meta(plan: PlanModel) -> EpicTriageMeta:
    """Return the triage metadata object, creating it when the plan has none.

    Creating one loses nothing: a non-object ``epic_triage_meta`` was already
    replaced by the loader, which recorded that fact as the top-level marker
    this write is about to clear.
    """
    meta = plan.get("epic_triage_meta")
    if isinstance(meta, dict):
        return cast(EpicTriageMeta, meta)
    created: EpicTriageMeta = {}
    plan["epic_triage_meta"] = created
    return created

def _write_record(plan: PlanModel, ids: Iterable[str]) -> None:
    """Persist a well-formed record and drop a stale corruption marker.

    The marker outlives the meta repair on purpose: triage rebuilds the meta
    wholesale, so only a real protection list re-opens the gate. Clearing it
    here is safe because the list is written in the same breath.
    """
    _protection_meta(plan)[PROTECTED_REVIEW_ISSUE_IDS_KEY] = _normalized_ids(ids)
    cast("dict[str, object]", plan).pop(EPIC_TRIAGE_META_CORRUPT_KEY, None)

def _planned_change(
    state: StateModel,
    plan: PlanModel,
    patterns: list[str],
    held: frozenset[str],
    *,
    action: str,
) -> _ProtectionChange:
    """Compute the effect of *patterns* on *held* without writing anything."""
    status_filter = (
        _PROTECT_STATUS_FILTER if action == _PROTECT else _UNPROTECT_STATUS_FILTER
    )
    resolved = _normalized_ids(
        resolve_ids_from_patterns(
            state, patterns, plan=plan, status_filter=status_filter
        )
    )
    targets = {issue_id for issue_id in resolved if _is_review_id(issue_id)}
    ignored = [issue_id for issue_id in resolved if not _is_review_id(issue_id)]
    targets.update(
        issue_id
        for issue_id in held
        if any(_pattern_matches(issue_id, pattern) for pattern in patterns)
    )
    if action == _PROTECT:
        return _ProtectionChange(
            changed=sorted(targets - held),
            unchanged=sorted(targets & held),
            ignored=ignored,
        )
    return _ProtectionChange(
        changed=sorted(targets & held),
        unchanged=sorted(targets - held),
        ignored=ignored,
    )

def _report(action: str, change: _ProtectionChange) -> None:
    """Print what changed in ``plan skip``'s voice: count, then ids."""
    if change.repaired:
        print(
            colorize(
                "  Re-established the protection record — it was unreadable "
                f"({change.detail}).",
                "yellow",
            )
        )
        if change.dropped:
            entries = "entry" if change.dropped == 1 else "entries"
            print(
                colorize(
                    f"  Dropped {change.dropped} unreadable {entries} that could "
                    "not be represented; every readable id was kept.",
                    "dim",
                )
            )
    if change.ignored:
        prefixes = " and ".join(REVIEW_PROTECTION_PREFIXES)
        print(
            colorize(
                f"  Ignored {len(change.ignored)} non-review item(s) — only "
                f"{prefixes} ids can be {_PAST[action]}: "
                f"{', '.join(change.ignored)}.",
                "yellow",
            )
        )
    if change.changed:
        print(
            colorize(
                f"  {_PAST[action].capitalize()} {len(change.changed)} review "
                f"item(s): {', '.join(change.changed)}.",
                "green",
            )
        )
    elif change.unchanged:
        label = "Already protected" if action == _PROTECT else "Not protected"
        print(
            colorize(
                f"  {label}: {', '.join(change.unchanged)} (no change).", "dim"
            )
        )
    elif change.ignored:
        # Something matched but nothing review-shaped was named: say so, or a
        # typo in a detector name reads like a successful hold.
        print(colorize(f"  Nothing was {_PAST[action]}.", "yellow"))
    else:
        print(colorize("  No matching issues found.", "yellow"))

def _with_repair(record: _Record, change: _ProtectionChange) -> _ProtectionChange:
    """Attach the repair facts the write that just happened has to report."""
    return _ProtectionChange(
        changed=change.changed,
        unchanged=change.unchanged,
        ignored=change.ignored,
        repaired=record.corrupt,
        detail=record.detail,
        dropped=record.dropped,
    )

def _apply_protect(
    state: StateModel, plan: PlanModel, patterns: list[str]
) -> _ProtectionChange:
    record = _read_record(plan)
    change = _planned_change(state, plan, patterns, record.ids, action=_PROTECT)
    if not (change.changed or record.corrupt or record.needs_write):
        return change
    _write_record(plan, record.ids | set(change.changed))
    # Same transaction, and after the record is written: a newly held id must
    # not stay in an automation-owned container that can still surface it in
    # ``next``. This reads the record back, so it must run on the repaired plan.
    clear_protected_triage_artifacts(plan, state)
    append_log_entry(plan, _PROTECT, issue_ids=change.changed, actor="user")
    return _with_repair(record, change)

def _apply_unprotect(
    state: StateModel, plan: PlanModel, patterns: list[str]
) -> _ProtectionChange:
    record = _read_record(plan)
    change = _planned_change(state, plan, patterns, record.ids, action=_UNPROTECT)
    if not (change.changed or record.corrupt or record.needs_write):
        return change
    # An empty list stays present: it is an explicit "protect nothing", and a
    # well-formed list is what tells the reader the record is readable again.
    _write_record(plan, record.ids - set(change.changed))
    append_log_entry(plan, _UNPROTECT, issue_ids=change.changed, actor="user")
    return _with_repair(record, change)

def _run_protection(
    args: argparse.Namespace, *, action: str, mutate: _Mutator
) -> None:
    runtime = command_runtime(args)
    require_issue_inventory(runtime.state)

    patterns = [pattern for pattern in getattr(args, "patterns", []) if pattern]
    if not patterns:
        raise UsageError("No patterns given.")

    state_file = runtime.state_path
    plan_file = plan_path_for_state(state_file) if state_file is not None else None

    # Read, decide, then write: a no-op must not rewrite the plan (saving bumps
    # its ``updated`` stamp and rewrites the state file for nothing).
    plan = load_plan(plan_file)
    record = _read_record(plan)
    preview = _planned_change(runtime.state, plan, patterns, record.ids, action=action)
    repair_due = bool(record.corrupt or record.needs_write)
    matched = bool(preview.changed or preview.unchanged or preview.ignored)
    if not (matched or repair_due):
        # Fail loudly like `plan unskip` (#674): a pattern resolving to
        # nothing must not exit 0 — a typo reads exactly like a hold. A
        # corrupt record is still repaired below on any invocation.
        raise UsageError(
            "No matching issues found for pattern(s): " + ", ".join(patterns)
        )
    if not (preview.changed or repair_due):
        _report(action, preview)
        return

    def _locked(state: StateModel, locked_plan: PlanModel) -> _ProtectionChange:
        # Re-read against the locked documents: the preview was taken without
        # the lock, so the authoritative record is the one inside the write.
        return mutate(state, locked_plan, patterns)

    change = plan_state_transaction(
        _locked,
        state_path=state_file,
        plan_path=plan_file,
    )
    _report(action, change)

def cmd_plan_protect(args: argparse.Namespace) -> None:
    """Hold review items: automated triage must leave them alone."""
    _run_protection(args, action=_PROTECT, mutate=_apply_protect)

def cmd_plan_unprotect(args: argparse.Namespace) -> None:
    """Release held review items back to automated triage."""
    _run_protection(args, action=_UNPROTECT, mutate=_apply_unprotect)

__all__ = ["cmd_plan_protect", "cmd_plan_unprotect"]
