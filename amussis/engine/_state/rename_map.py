"""Pre-v4 -> v4 rename callable builders (identity contract §6.2).

Reads on-disk pre-v4 documents — the target *and* any per-language
siblings beside it — and returns a rename function: exact map hits for
known ids (collision-suffixed identically to the state step), the pure
re-key rule for plan-only refs (e.g. superseded originals) — but ONLY
when some document in the set is still pre-v4. On an all-v4+ set the
callable is the identity: re-running the pure rule here would corrupt
already-migrated ids (an all-digit 8-hex digest is indistinguishable
from a line number out of context).

The sibling inclusion is load-bearing: pre-v5 language scans wrote
``state-<lang>.json``, so the mainstream upgrade has v3 records only in
a sibling while the target is absent or already v4/v5. Gating the
paired-plan rewrite on the target's version alone left those plan refs
keyed by dead positional ids forever. Kept leaf-sized so the
grandfathered ``persistence.py`` stays at its baseline.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.engine._state.id_migration import pre_v4_id_rename_map, rekey_v3_id
from amussis.engine._state.state_consolidation import sibling_state_files
from amussis.engine.plan_state import rewrite_plan_refs


def _read_document(path: Path) -> dict[str, Any]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def v4_rename_for(state_path: Path) -> Callable[[str], str]:
    """Return the rename callable for a transaction about to save v4.

    Combines the target's pre-v4 map with every canonical sibling's
    pre-v4 map, target first: a sibling being absorbed by the same
    transaction re-keys its ids exactly as the sibling migration does,
    and live plan refs must follow in that same transaction. Identity
    only when no document in the set is pre-v4.
    """
    combined: dict[str, str] = {}
    any_pre_v4 = False
    target_map = pre_v4_id_rename_map(_read_document(state_path))
    if target_map is not None:
        any_pre_v4 = True
        combined.update(target_map)
    for sibling in sibling_state_files(state_path):
        sibling_map = pre_v4_id_rename_map(_read_document(sibling))
        if sibling_map is None:
            continue
        any_pre_v4 = True
        for old_id, new_id in sibling_map.items():
            combined.setdefault(old_id, new_id)
    if not any_pre_v4:
        return lambda value: value
    return lambda value: combined.get(value, rekey_v3_id(value))


def paired_plan_changed(
    plan_path: Path,
    state_path: Path,
    plan_io: tuple[
        Callable[[Path], dict[str, Any]], Callable[[dict[str, Any], Path], None]
    ],
) -> bool:
    """Rewrite live refs in the plan beside ``state_path``; report writes.

    Identity rename (already-v4 document set) and missing plans are
    no-ops. Load/save go through injected callables (the plan facade) so
    this leaf stays free of persistence imports. Returns True when the
    plan was written, so callers can roll it back if their write then
    fails.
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
