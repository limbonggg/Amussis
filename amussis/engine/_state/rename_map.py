"""v3 -> v4 rename callable builder (identity contract §6.2).

Reads the on-disk v3 document (still v3 until the transaction saves) and
returns a rename function: exact map hits for known ids (collision-suffixed
identically to the state step), the pure re-key rule for plan-only refs
(e.g. superseded originals) — but ONLY when the on-disk document is v3.
On a v4 document the callable is the identity: re-running the pure rule
here would corrupt already-migrated ids (an all-digit 8-hex digest is
indistinguishable from a line number out of context). Kept leaf-sized so
the grandfathered ``persistence.py`` stays at its baseline.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.engine._state.id_migration import disambiguate_id, rekey_v3_id
from amussis.engine.plan_state import rewrite_plan_refs


def _declared_version(data: dict[str, Any]) -> int:
    raw = data.get("version")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 1


def v4_rename_for(state_path: Path) -> Callable[[str], str]:
    """Return the rename callable for a transaction about to save v4."""
    rename_map: dict[str, str] = {}
    try:
        parsed = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        parsed = {}
    on_disk = parsed if isinstance(parsed, dict) else {}
    if _declared_version(on_disk) != 3:
        return lambda value: value
    raw = on_disk.get("work_items") or on_disk.get("issues")
    if isinstance(raw, dict):
        taken: set[str] = set()
        for old, rec in raw.items():
            if not isinstance(old, str):
                continue
            new_id = rekey_v3_id(old, rec if isinstance(rec, dict) else {})
            if new_id != old:
                new_id = disambiguate_id(new_id, taken)
            taken.add(new_id)
            rename_map[old] = new_id
    return lambda value: rename_map.get(value, rekey_v3_id(value))


def paired_plan_changed(
    plan_path: Path,
    state_path: Path,
    plan_io: tuple[
        Callable[[Path], dict[str, Any]], Callable[[dict[str, Any], Path], None]
    ],
) -> bool:
    """Rewrite live refs in the plan beside ``state_path``; report writes.

    Identity rename (already-v4 document) and missing plans are no-ops.
    Load/save go through injected callables (the plan facade) so this
    leaf stays free of persistence imports. Returns True when the plan
    was written, so callers can roll it back if their write then fails.
    """
    load_plan, save_plan = plan_io
    if not plan_path.exists():
        return False
    plan = load_plan(plan_path)
    before = json.dumps(plan, sort_keys=True)
    rewrite_plan_refs(plan, v4_rename_for(state_path))
    if before == json.dumps(plan, sort_keys=True):
        return False
    save_plan(plan, plan_path)
    return True


def write_with_paired_plan(
    state_path: Path,
    write_state: Callable[[], None],
    plan_io: tuple[
        Callable[[Path], dict[str, Any]], Callable[[dict[str, Any], Path], None]
    ],
    *,
    restore_plan: Callable[[Path, str | None], Any],
) -> None:
    """Write state, rewriting the paired plan first (§6.2 atomicity).

    The on-disk v3->v4 rename rewrites live plan refs before the caller's
    state write; if that write fails, the plan snapshot is restored so
    neither document advances alone.
    """
    plan_path = state_path.parent / "plan.json"
    try:
        snapshot = plan_path.read_text(encoding="utf-8")
    except OSError:
        snapshot = None
    changed = paired_plan_changed(plan_path, state_path, plan_io)
    try:
        write_state()
    except (OSError, ValueError, TypeError, KeyError):
        if changed:
            restore_plan(plan_path, snapshot)
        raise


__all__ = ["paired_plan_changed", "v4_rename_for", "write_with_paired_plan"]
