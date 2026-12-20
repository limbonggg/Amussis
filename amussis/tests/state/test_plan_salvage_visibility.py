"""A salvaged embedded plan is a repair and must be reported and preserved.

When the embedded plan fails validation the load replaces it with an almost
empty plan carrying only the salvaged protection record. Without a repair
report entry that replacement was invisible: no pre-repair copy was kept, and
the next mutating command persisted the emptied plan.
"""

from __future__ import annotations

import json

from amussis.engine._state import persistence
from amussis.engine._state.schema import CURRENT_VERSION
from amussis.engine._plan.schema import PLAN_VERSION

_BROKEN_PLAN = {
    "version": PLAN_VERSION,
    # Overlap is rejected by validate_plan, after defaults have normalized
    # the containers, so the payload reaches the salvage branch.
    "queue_order": ["smells::a.py::eval_exec"],
    "skipped": {"smells::a.py::eval_exec": {"kind": "permanent"}},
}


def test_embedded_plan_salvage_is_reported_and_quarantined(tmp_path, capsys):
    state_path = tmp_path / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "version": CURRENT_VERSION,
                "work_items": {},
                "stats": {},
                "plan": _BROKEN_PLAN,
            }
        ),
        encoding="utf-8",
    )

    loaded = persistence.load_state(state_path)

    plan = loaded.get("plan") or {}
    assert plan.get("queue_order") == [], "the unreadable plan was salvaged to empty"
    preserved = list(tmp_path.glob("state.json.corrupted*"))
    assert preserved, "the pre-repair document must survive the salvage"
    assert "repaired" in capsys.readouterr().err.lower()
