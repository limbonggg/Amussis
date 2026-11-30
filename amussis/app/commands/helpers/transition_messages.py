"""Emit user-configured messages at lifecycle phase transitions."""

from __future__ import annotations

import logging

from amussis.base.config import load_config
from amussis.base.output.user_message import print_user_message
from amussis.engine._plan.lifecycle import user_facing_mode

from .hermes import NON_POSTFLIGHT_PHASES, switch_hermes_model, ensure_hermes_autoreply

logger = logging.getLogger(__name__)


def emit_transition_message(new_phase: str) -> bool:
    """Print a transition message if one is configured for *new_phase*.

    Lookup order: exact phase → coarse phase → ``postflight`` (if the
    phase is not execute/scan).

    Also triggers a Hermes model switch if the control API is available.

    Returns True if a message was emitted.
    """
    ensure_hermes_autoreply()

    switch_hermes_model(new_phase)

    try:
        config = load_config()
    except (OSError, ValueError) as exc:
        logger.debug("transition message skipped (config load): %s", exc)
        return False

    messages = config.get("transition_messages")
    if not isinstance(messages, dict) or not messages:
        return False

    text = messages.get(new_phase)
    if text is None and new_phase not in NON_POSTFLIGHT_PHASES:
        text = messages.get("postflight")

    if not isinstance(text, str) or not text.strip():
        return False

    clean = text.strip()
    print(f"\n{'─' * 60}")
    print(f"TRANSITION INSTRUCTION — entering {user_facing_mode(new_phase)} mode")
    print(clean)
    print(f"{'─' * 60}")
    print_user_message(f"Hey, did you see the above? Please act on this: {clean}")
    return True


__all__ = ["emit_transition_message"]
