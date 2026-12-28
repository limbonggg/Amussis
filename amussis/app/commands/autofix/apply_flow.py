"""Apply and reporting helpers for autofix command flows."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from amussis import state as state_mod
from amussis.app.commands.helpers.lang import resolve_lang
from amussis.app.commands.helpers.query import write_query
from amussis.app.commands.helpers.queue_progress import show_score_with_plan_context
from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.app.commands.helpers.state import state_path
from amussis.base.discovery.file_paths import rel
from amussis.base.output.terminal import colorize
import amussis.intelligence.narrative.core as narrative_mod
from amussis.state_score_snapshot import measured_score_snapshot

from .apply_retro import (
    _cascade_unused_import_cleanup,
    _SKIP_REASON_LABELS,
    _print_fix_retro,
    _print_unmatched_fixed_symbols,
    _resolve_fixer_results,
    _warn_uncommitted_changes,
)
from .fixer_selection import _COMMAND_POST_FIX

if TYPE_CHECKING:
    from amussis.languages.framework import FixerConfig, LangRun


def _detect(fixer: FixerConfig, path: Path) -> list[dict]:
    print(colorize(f"\nDetecting {fixer.label}...", "dim"), file=sys.stderr)
    entries = fixer.detect(path)
    file_count = len(set(entry["file"] for entry in entries))
    print(
        colorize(
            f"  Found {len(entries)} {fixer.label} across {file_count} files\n", "dim"
        ),
        file=sys.stderr,
    )
    return entries


def _fix_result_symbols(result: dict) -> str:
    removed = result.get("removed", [])
    if not removed:
        return result.get("summary", "fixed")
    symbols = ", ".join(removed[:5])
    if len(removed) > 5:
        symbols += f" (+{len(removed) - 5})"
    return symbols


def _print_fix_result(result: dict) -> None:
    symbols = _fix_result_symbols(result)
    extra = f"  ({result['lines_removed']} lines)" if result.get("lines_removed") else ""
    print(f"  {rel(result['file'])}{extra}  →  {symbols}")
    warning = result.get("warning")
    if warning:
        print(colorize(f"    warning: {warning}", "yellow"))


def _print_fix_summary(
    fixer: FixerConfig,
    results: list[dict],
    total_items: int,
    total_lines: int,
    dry_run: bool,
) -> None:
    verb = fixer.dry_verb if dry_run else fixer.verb
    lines_str = f" ({total_lines} lines)" if total_lines else ""
    print(
        colorize(
            f"\n  {verb} {total_items} {fixer.label} across {_file_count(results)} files{lines_str}\n",
            "bold",
        )
    )
    for result in results[:30]:
        _print_fix_result(result)
    if len(results) > 30:
        print(f"  ... and {len(results) - 30} more")


def _file_count(results: list[dict]) -> int:
    return len({result["file"] for result in results})


def _apply_resolution_to_plan(
    plan: dict,
    resolved_ids: list[str],
    *,
    actor: str = "autofix",
    state: dict | None = None,
) -> None:
    """Route autofix resolutions through living-plan authority.

    Autofix already flipped state to ``fixed``; this mirrors the resolve
    living-plan path so queue, clusters, steps, and the commit ledger
    move in the same transaction: purge queue membership (history kept
    in clusters), log the resolve under ``actor``, auto-complete steps
    (with state-aware ref sets when state is available), sync manual
    cluster statuses scoped to the holding clusters, and record the
    fixed ids as uncommitted work. Pure plan mutation — the caller
    owns the locks and the save.
    """
    if not resolved_ids:
        return
    from amussis.base.enums import Status as _Status
    from amussis.engine.plan_ops import (
        append_log_entry,
        auto_complete_steps,
        clusters_holding,
        purge_ids,
        sync_manual_cluster_statuses,
    )
    from amussis.engine.plan_state import add_uncommitted_issues

    holding = clusters_holding(plan, resolved_ids)  # type: ignore[arg-type]
    purge_ids(plan, resolved_ids)  # type: ignore[arg-type]
    append_log_entry(
        plan,
        "resolve",
        issue_ids=resolved_ids,
        actor=actor,
        detail={"status": _Status.FIXED},
    )
    if state is not None:
        from amussis.app.commands.resolve.living_plan import (
            _move_resolved_cluster_members_to_end,
            _restore_resolved_cluster_members,
            _step_ref_sets,
        )

        # Mirror the resolve living-plan: restore resolved members as
        # cluster history so the status sync can complete the cluster
        # (purge stripped them; an empty cluster never completes via
        # the member-status rule).
        _restore_resolved_cluster_members(plan, resolved_ids)
        _move_resolved_cluster_members_to_end(plan, resolved_ids)
        resolved_refs, open_refs = _step_ref_sets(state, resolved_ids)
        auto_complete_steps(plan, resolved_refs=resolved_refs, open_refs=open_refs)  # type: ignore[arg-type]
        sync_manual_cluster_statuses(  # type: ignore[arg-type]
            plan,
            state,
            actor=actor,
            only_names=holding,
        )
    else:
        auto_complete_steps(plan)  # type: ignore[arg-type]
    add_uncommitted_issues(plan, resolved_ids)  # type: ignore[arg-type]


def _apply_and_report(
    args: argparse.Namespace,
    path: Path,
    fixer: FixerConfig,
    fixer_name: str,
    entries: list[dict],
    results: list[dict],
    total_items: int,
    lang: LangRun | None,
    skip_reasons: dict[str, int] | None = None,
) -> None:
    state_file = state_path(args)

    def _resolve(state: state_mod.StateModel):
        prev_snapshot = state_mod.score_snapshot(state)
        resolved, unmatched = _resolve_fixer_results(
            cast(dict, state), results, fixer.detector, fixer_name
        )
        return state, prev_snapshot, resolved, unmatched

    # When a living plan exists, flip state and plan in one
    # transaction (state -> plan lock order) so the queue never keeps
    # ids the fixer just resolved. Without a living plan, the plain
    # state-only door keeps working.
    from amussis.engine.plan_state import has_living_plan, plan_path_for_state

    plan_file = plan_path_for_state(Path(state_file))
    if has_living_plan(plan_file):
        from amussis.state_io import mutate_state_and_plan

        def _both(state: state_mod.StateModel, plan: dict):
            prev_snapshot = state_mod.score_snapshot(state)
            resolved, unmatched = _resolve_fixer_results(
                cast(dict, state), results, fixer.detector, fixer_name
            )
            _apply_resolution_to_plan(
                plan, resolved, actor="autofix", state=cast(dict, state)
            )
            return state, prev_snapshot, resolved, unmatched

        state, prev, resolved_ids, unmatched = mutate_state_and_plan(
            _both, Path(state_file), plan_path=plan_file
        )
    else:
        state, prev, resolved_ids, unmatched = state_mod.mutate_state(
            _resolve, state_file
        )

    # The save above persisted the resolution; only now report the
    # symbols that matched no record.
    _print_unmatched_fixed_symbols(unmatched)

    # Measured for the query payload below: autofix resolves records but
    # does not re-measure, so stored placeholders on an incomplete-only
    # state must not be re-asserted. Prev stays raw (delta-only).
    new = measured_score_snapshot(state)
    print(f"\n  Auto-resolved {len(resolved_ids)} issues in state")
    show_score_with_plan_context(cast(dict, state), prev)

    if fixer.post_fix:
        post_fix = fixer.post_fix

        def _apply_post_fix(state: state_mod.StateModel):
            result = post_fix(
                path, cast(dict, state), prev.overall or 0, False, lang=lang
            )
            # The cascade post-fix returns its unmatched count; other
            # hooks return None. A bool is an int subclass, so a legacy
            # hook returning a success flag must not pass as a count.
            return (
                state,
                result
                if isinstance(result, int) and not isinstance(result, bool)
                else 0,
            )

        state, cascade_unmatched = state_mod.mutate_state(
            _apply_post_fix, state_file
        )
        _print_unmatched_fixed_symbols(cascade_unmatched)

    if skip_reasons is None:
        skip_reasons = {}
    fix_lang = resolve_lang(args)
    fix_lang_name = fix_lang.name if fix_lang else None
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(lang=fix_lang_name, command="autofix"),
    )
    typecheck_cmd = getattr(lang, "typecheck_cmd", "")
    if typecheck_cmd:
        next_action = f"Run `{typecheck_cmd}` to verify, then `amussis scan` to update state"
    else:
        next_action = "Run `amussis scan` to update state"

    write_query(
        {
            "command": "autofix",
            "fixer": fixer_name,
            "files_fixed": _file_count(results),
            "items_fixed": total_items,
            "issues_resolved": len(resolved_ids),
            "overall_score": new.overall,
            "objective_score": new.objective,
            "strict_score": new.strict,
            "prev_overall_score": prev.overall,
            "prev_objective_score": prev.objective,
            "prev_strict_score": prev.strict,
            "skip_reasons": skip_reasons,
            "next_action": next_action,
            "narrative": narrative,
        }
    )
    _print_fix_retro(fixer_name, len(entries), total_items, len(resolved_ids), skip_reasons)


def _report_dry_run(
    args: argparse.Namespace,
    fixer_name: str,
    entries: list[dict],
    results: list[dict],
    total_items: int,
) -> None:
    runtime = command_runtime(args)
    fix_lang = resolve_lang(args)
    fix_lang_name = fix_lang.name if fix_lang else None
    state = runtime.state
    narrative = narrative_mod.compute_narrative(
        state,
        context=narrative_mod.NarrativeContext(lang=fix_lang_name, command="autofix"),
    )
    write_query(
        {
            "command": "autofix",
            "fixer": fixer_name,
            "dry_run": True,
            "files_would_fix": _file_count(results),
            "items_would_fix": total_items,
            "narrative": narrative,
        }
    )

    skipped = len(entries) - total_items
    if skipped > 0:
        print(colorize("\n  ── Review ──", "dim"))
        print(
            colorize(
                f"  {total_items} of {len(entries)} entries would be fixed ({skipped} skipped).",
                "dim",
            )
        )
        for question in [
            "Do the sample changes look correct? Any false positives?",
            "Are the skipped items truly unfixable, or could the fixer be improved?",
            "Ready to run without --dry-run? (commit a checkpoint first!)",
        ]:
            print(colorize(f"  - {question}", "dim"))


_COMMAND_POST_FIX["debug-logs"] = _cascade_unused_import_cleanup
_COMMAND_POST_FIX["dead-useeffect"] = _cascade_unused_import_cleanup


__all__ = [
    "_SKIP_REASON_LABELS",
    "_apply_and_report",
    "_detect",
    "_print_fix_summary",
    "_print_fix_retro",
    "_print_unmatched_fixed_symbols",
    "_report_dry_run",
    "_resolve_fixer_results",
    "_warn_uncommitted_changes",
]
