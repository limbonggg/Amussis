"""`plan apply`: materialize a bulk plan-organization payload.

A pure materialization door: the payload's ``cluster``/``defer``/``queue``
actions are applied through the engine's existing operations inside ONE
state+plan transaction (``plan_state_transaction``, the door
resolve/skip/reopen use) and the engine runs ``reconcile_plan`` exactly
once after materialization, inside that same transaction. The
transactional door is load-bearing, not ceremony: reconcile reads *and
writes* the state document (e.g. protected-review clears flip work-item
status in place), so the state it consumes must be the locked,
to-be-saved one — a snapshot loaded outside the lock would lose those
flips while the plan-side effects persist, and would race a concurrent
scan. Nothing completes anything here beyond what reconcile itself
does: an id absent from the payload is untouched by materialization,
completion authority stays with ``resolve`` / ``skip --permanent`` /
``reopen``, and there are no triage-completion side effects (no stage
purge/archive/progression).

Exit mapping (the funnel in ``cli.py`` owns it; this module only raises):

* malformed payload (bad ``schema_version``, unknown action/id, missing
  field) -> :class:`UsageError`, exit 2, naming *every* violation;
* well-formed but refused (synthetic id targeted, protected review item)
  -> the engine raises :class:`PlanGateBlockedError`, exit 3, passed
  through untouched;
* lock contention -> ``LockTimeoutError`` from the write door, exit 3.

``repo_root`` is resolved here via :func:`get_project_root` and passed to
the engine explicitly — resolution must never fall back to the caller's
working directory by accident. ``--state`` resolution goes through the
shared :func:`state_path` helper, so the outside-project refusal every
sibling mutating plan command honors applies here too.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.state import state_path
from amussis.app.commands.plan.override.io import plan_state_transaction
from amussis.base.config import operator_scope_overrides, target_strict_for_state
from amussis.base.exception_sets import UsageError
from amussis.base.output.emit import emit_document
from amussis.base.project_root import get_project_root
from amussis.engine.plan_state import PlanModel, load_plan, plan_path_for_state
from amussis.state_io import StateModel, load_state


def _read_payload_file(payload_file: str, *, max_bytes: int | None = None) -> Any:
    """Read and JSON-parse the payload; UsageError names the file either way."""
    path = Path(payload_file)
    if max_bytes is None:
        from amussis.engine.plan_ops import MAX_PAYLOAD_BYTES

        max_bytes = MAX_PAYLOAD_BYTES
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except OSError as exc:
        raise UsageError(
            f"plan apply: cannot read payload file {path}: "
            f"{exc.strerror or exc}"
        ) from exc
    if len(raw) > max_bytes:
        raise UsageError(
            f"plan apply: payload file {path} exceeds the "
            f"{max_bytes}-byte limit"
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UsageError(
            f"plan apply: payload file {path} is not valid UTF-8: {exc}"
        ) from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise UsageError(
            f"plan apply: payload file {path} is not valid JSON: {exc.msg} "
            f"(line {exc.lineno}, column {exc.colno})"
        ) from exc


def cmd_plan_apply(args: argparse.Namespace) -> None:
    """Validate a payload, then materialize it in one state+plan transaction."""
    # Call-time facade imports: names are looked up on the facade module
    # per invocation (the seam tests patch for failure paths), and
    # importing this command never pulls the engine apply surface eagerly.
    from amussis.engine.plan_ops import apply_plan_payload, validate_apply_payload

    payload = _read_payload_file(args.payload_file)

    # Validation-first, fail closed: every shape violation is named, and
    # nothing materializes (real run) or is previewed (dry run) after.
    violations = validate_apply_payload(payload)
    if violations:
        detail = "\n".join(f"  - {violation}" for violation in violations)
        raise UsageError(
            f"plan apply: payload rejected "
            f"({len(violations)} violation(s)):\n{detail}"
        )

    repo_root = get_project_root()
    state_file = state_path(args)
    plan_file = plan_path_for_state(state_file)
    runtime_config = getattr(getattr(args, "runtime", None), "config", None)
    operator_config = (
        runtime_config if runtime_config is not None else operator_scope_overrides()
    )

    if getattr(args, "dry_run", False):
        # No-write preview: materialize (with its one reconcile) on deep
        # copies of the loaded documents; no write door is entered.
        preview_state = copy.deepcopy(load_state(state_file))
        preview_plan = copy.deepcopy(load_plan(plan_file))
        summary = apply_plan_payload(
            preview_plan,
            payload,
            repo_root=repo_root,
            state=preview_state,
            target_strict=target_strict_for_state(
                preview_state, config=operator_config
            ),
        )
        emit_document({**summary, "dry_run": True})
        print("(dry run — nothing persisted)", file=sys.stderr)
        return

    captured: dict[str, Any] = {}

    def _materialize(state: StateModel, plan_doc: PlanModel) -> None:
        # Summary rides the closure: the engine returns
        # {"applied": int, "actions": {kind: count}} with no queue_order,
        # and the transaction would adopt a returned plan-shaped dict /
        # mishandle a stray one. In-place is the contract. State comes
        # from inside the transaction: reconcile may write it, and the
        # door saves both documents or neither.
        captured["summary"] = apply_plan_payload(
            plan_doc,
            payload,
            repo_root=repo_root,
            state=state,
            target_strict=target_strict_for_state(state, config=operator_config),
        )
        return None

    plan_state_transaction(
        _materialize, state_path=state_file, plan_path=plan_file
    )
    emit_document(captured["summary"])


__all__ = ["cmd_plan_apply"]
