"""Repair command for rebuilding state from surviving plan metadata."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.command_runtime import command_runtime
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import load_plan, plan_path_for_state
from amussis.state_ops import (
    has_saved_plan_without_scan,
    reconcile_saved_plan_skips,
    reconstruct_state_from_saved_plan,
)
from amussis.state_io import (
    empty_state,
    get_state_file,
    mutate_state,
    scan_reconstructed_issue_count,
    scan_source,
)


def _resolved_state_file(runtime) -> Path:
    state_path = runtime.state_path
    if isinstance(state_path, Path):
        return state_path
    return get_state_file()


def _has_repairable_metadata(state: Any, plan: Any) -> bool:
    """True when the plan holds metadata that can rebuild or re-skip state.

    Read-only pre-check so the command can decline without writing a state file
    that did not exist; ``_rebuild_state`` repeats it under the lock, where the
    answer is authoritative.
    """
    if scan_source(state) != "scan" and has_saved_plan_without_scan(empty_state(), plan):
        return True
    _, restored_skips = reconcile_saved_plan_skips(state, plan)
    return bool(restored_skips)


def _replace_state(state: Any, rebuilt: Any) -> None:
    """Adopt ``rebuilt`` in place so ``mutate_state`` persists the new document.

    The read-only marker is a verdict about the document on disk, not about
    any one snapshot of its keys.  Adopting a rebuilt copy must not launder a
    forward-incompatible state into a writable one, or the repair command
    would overwrite the very file it is supposed to refuse to touch.
    """
    if rebuilt is state:
        return
    forward_incompatible = state.get("_forward_incompatible")
    state.clear()
    state.update(rebuilt)
    if forward_incompatible:
        state["_forward_incompatible"] = forward_incompatible


def _rebuild_state(
    state: Any,
    plan: Any,
) -> tuple[bool, int, int, str]:
    """Rebuild ``state`` from plan metadata (the locked half of the command).

    ``mutate_state`` saves the object it handed us, so everything here mutates
    ``state`` in place instead of returning a replacement document. The reported
    numbers come from this object, not from ``runtime.state``, which is a
    different document once the door reloads from disk.
    """
    rebuilt_from_plan = False
    if scan_source(state) != "scan" and has_saved_plan_without_scan(empty_state(), plan):
        base = empty_state()
        base["plan"] = plan
        _replace_state(state, reconstruct_state_from_saved_plan(base, plan))
        rebuilt_from_plan = True

    repaired, restored_skips = reconcile_saved_plan_skips(state, plan)
    _replace_state(state, repaired)
    state["plan"] = plan
    return (
        rebuilt_from_plan,
        restored_skips,
        scan_reconstructed_issue_count(state),
        scan_source(state),
    )


def _no_repair_reason(state: Any, state_file: Path, plan: Any, plan_path: Path) -> str:
    """Why there is nothing to repair, phrased so the remedy is actionable.

    Three different situations collapse into the same false from
    ``_has_repairable_metadata``, and they want three different next commands:
    no plan on disk at all, a plan that holds nothing rebuildable, and a state
    that was never damaged.
    """
    if not plan_path.exists():
        return (
            f"Nothing to repair: no saved plan at {plan_path}.\n"
            "  `plan repair-state` rebuilds state from surviving plan metadata, so "
            "there is no source to rebuild from.\n"
            "  Run `amussis scan` then `amussis plan` to create one."
        )
    if scan_source(state) == "scan":
        return (
            f"Nothing to repair: {state_file.name} is backed by a current scan, "
            f"and {plan_path.name} adds no metadata it is missing.\n"
            "  `plan repair-state` is a recovery command for lost scan data; "
            "check `amussis status` if state looks wrong."
        )
    return (
        f"Nothing to repair: {plan_path.name} holds no rebuildable plan metadata "
        f"and no skip dispositions to restore into {state_file.name}.\n"
        "  Run `amussis plan` to write plan metadata, or `amussis scan` "
        "to restore scan-derived state."
    )


def cmd_plan_repair_state(args: argparse.Namespace) -> None:
    """Rebuild persisted state from live plan metadata when scan data is gone."""
    runtime = command_runtime(args)
    state_file = _resolved_state_file(runtime)
    plan_path = plan_path_for_state(state_file)
    legacy_plan = state_file.parent / "plan.json"
    plan_source = (
        legacy_plan
        if plan_path != legacy_plan
        and not plan_path.exists()
        and legacy_plan.exists()
        else plan_path
    )
    plan = load_plan(plan_path)

    state = runtime.state
    if not _has_repairable_metadata(state, plan):
        raise PlanGateBlockedError(
            _no_repair_reason(state, state_file, plan, plan_source),
            details={
                "state_file": str(state_file),
                "plan_file": str(plan_source),
                "plan_exists": plan_source.exists(),
                "scan_source": scan_source(state),
            },
        )

    (
        rebuilt_from_plan,
        restored_skips,
        reconstructed_count,
        source_after,
    ) = mutate_state(
        lambda current: _rebuild_state(current, plan),
        state_file,
    )

    if reconstructed_count:
        print(
            colorize(
                f"  Rebuilt {state_file.name} from {plan_source.name} "
                f"({reconstructed_count} open review item(s)).",
                "green",
            )
        )
    if restored_skips:
        print(
            colorize(
                f"  Restored {restored_skips} plan skip disposition(s) into state.",
                "green",
            )
        )
    if source_after != "scan":
        print(
            colorize(
                "  Scan-derived scores and metrics remain unavailable until you run `amussis scan`.",
                "dim",
            )
        )


__all__ = ["cmd_plan_repair_state"]
