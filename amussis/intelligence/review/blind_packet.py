"""Blind-review packet construction shared by app runners and intelligence.

Pure transform only: deep-copy the packet, drop score-anchoring keys,
redirect workflow steps that point at the score-carrying query artifact, and
sanitize config hints. Lives beside the packet core so the coordinator
hashes the exact bytes reviewers see without an app-layer import.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

_BLIND_PACKET_DROP_KEYS = {
    "blind_packet_sha256",
    "blind_packet_hmac",
    "narrative",
    "next_command",
    "score_snapshot",
    "strict_target",
    "strict_target_progress",
    "subjective_at_target",
}

_BLIND_CONFIG_SCORE_HINT_KEYS = {
    "target_strict_score",
    "strict_target_score",
    "target_score",
    "strict_score",
    "objective_score",
    "overall_score",
    "verified_strict_score",
}

_BLIND_PACKET_REFERENCE = "this blind packet"


def blind_workflow(workflow: list[Any]) -> list[Any]:
    """Return *workflow* with query-artifact pointers redirected to this packet.

    The full packet's step 1 sends the reviewer to ``.amussis/query.json``
    for context, excerpts, and investigation batches. The blind copy strips
    the score anchors from that artifact but keeps the packet data itself, so
    a step that still names query.json would send the reviewer straight back
    to the anchors the blind copy exists to hide. The replacement refers to
    the blind packet, which carries the same sections; every other step
    passes through unchanged.
    """
    redirected: list[Any] = []
    for step in workflow:
        if isinstance(step, str):
            redirected.append(
                step.replace(".amussis/query.json", _BLIND_PACKET_REFERENCE).replace(
                    "query.json", _BLIND_PACKET_REFERENCE
                )
            )
        else:
            redirected.append(step)
    return redirected



def _build_blind_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Return a blind-review packet with score anchoring metadata removed."""
    blind = deepcopy(packet)
    for key in _BLIND_PACKET_DROP_KEYS:
        blind.pop(key, None)

    workflow = blind.get("workflow")
    if isinstance(workflow, list):
        blind["workflow"] = blind_workflow(workflow)

    config = blind.get("config")
    if isinstance(config, dict):
        sanitized = _sanitize_blind_config(config)
        if sanitized:
            blind["config"] = sanitized
        else:
            blind.pop("config", None)
    return blind


def build_blind_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Public wrapper for blind packet sanitization."""
    return _build_blind_packet(packet)


def _sanitize_blind_config(config: dict[str, Any]) -> dict[str, Any]:
    """Drop score/target hints from config while preserving unrelated options."""
    sanitized: dict[str, Any] = {}
    for key, value in config.items():
        lowered = key.strip().lower()
        if not lowered:
            continue
        if lowered in _BLIND_CONFIG_SCORE_HINT_KEYS:
            continue
        if "target" in lowered:
            continue
        if lowered.endswith("_score"):
            continue
        sanitized[key] = value
    return sanitized


__all__ = ["blind_workflow", "build_blind_packet"]
