"""Workflow mode resolution for triage guardrails.

Triage guardrails are active by default: stale review work blocks until it is
triaged or explicitly bypassed. ``AMUSSIS_WORKFLOW_MODE=direct`` is the opt-in
runtime override that skips optional triage ceremony gates; setting
``AMUSSIS_WORKFLOW_MODE=triage`` explicitly keeps the normal triage guardrails
(identical to the unset/invalid default).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Literal

WorkflowMode = Literal["direct", "triage"]

DEFAULT_WORKFLOW_MODE: WorkflowMode = "triage"
WORKFLOW_MODE_ENV_VAR = "AMUSSIS_WORKFLOW_MODE"


def resolve_workflow_mode(
    plan: Mapping[str, Any] | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> WorkflowMode:
    """Resolve the active workflow mode (``"direct"`` or ``"triage"``).

    The default is ``"triage"`` so guardrails stay active unless the operator
    opts in with ``AMUSSIS_WORKFLOW_MODE=direct``. ``"triage"`` (case-insensitive)
    keeps guardrails active; unset, blank, or unrecognized values fall back to
    the default. ``plan`` is accepted for call-site compatibility; mode is
    controlled by the explicit environment override, never implied by plan shape.
    """
    del plan
    source_env = os.environ if env is None else env
    raw_override = source_env.get(WORKFLOW_MODE_ENV_VAR)
    if isinstance(raw_override, str):
        normalized = raw_override.strip().lower()
        if normalized == "direct":
            return "direct"
        if normalized == "triage":
            return "triage"
    return DEFAULT_WORKFLOW_MODE


def is_direct_mode_forced(env: Mapping[str, str] | None = None) -> bool:
    """Return True when ``AMUSSIS_WORKFLOW_MODE`` is explicitly set to ``"direct"``."""
    return resolve_workflow_mode(env=env) == "direct"


__all__ = [
    "DEFAULT_WORKFLOW_MODE",
    "WORKFLOW_MODE_ENV_VAR",
    "WorkflowMode",
    "is_direct_mode_forced",
    "resolve_workflow_mode",
]
