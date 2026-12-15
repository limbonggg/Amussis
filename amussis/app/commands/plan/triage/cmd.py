"""Handler for `plan triage` command entrypoint."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.state import require_issue_inventory
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_triage import TriageScopeCorrupt

from .services import default_triage_services
from .workflow import run_triage_workflow

def cmd_plan_triage(args: argparse.Namespace) -> None:
    """Run staged triage workflow: strategize -> observe -> reflect -> organize -> enrich -> sense-check -> commit.

    A corrupt persisted frozen scope fails closed at this boundary —
    triage never silently widens to the whole live set. The user recovers
    by re-freezing (remove the corrupt ``active_triage_issue_ids`` value
    or restart triage), never by having the scope discarded for them.
    """
    triage_services = default_triage_services()
    try:
        run_triage_workflow(
            args,
            services=triage_services,
            require_issue_inventory_fn=require_issue_inventory,
        )
    except TriageScopeCorrupt as exc:
        raise PlanGateBlockedError(
            "The frozen triage scope is unreadable; nothing was triaged. "
            f"({exc.detail}) Remove or repair the "
            '"active_triage_issue_ids" list under "epic_triage_meta" in '
            "the embedded plan in state.json, then re-run `amussis plan triage` to freeze a "
            "fresh scope."
        ) from exc


__all__ = [
    "cmd_plan_triage",
]
