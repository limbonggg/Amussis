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

from amussis.base.discovery.backup_rotation import read_document_text
from amussis.engine._state.id_migration import pre_v4_id_rename_map, rekey_v3_id
from amussis.engine._state.persistence_paths import sibling_state_files
from amussis.engine.plan_state import rewrite_plan_refs


def _read_document(path: Path) -> dict[str, Any]:
    # Shared document cap: a repository can ship an arbitrarily large
    # sibling state file, and this runs on the ordinary plan-load path.
    try:
        parsed = json.loads(read_document_text(path))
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


__all__ = ["v4_rename_for"]
