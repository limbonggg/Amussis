"""Blind-review packet construction shared by app runners and intelligence.

Pure transform only: deep-copy the packet, drop score-anchoring keys at
every depth, redirect workflow steps that point at the score-carrying query
artifact, and sanitize config hints. Lives beside the packet core so the
coordinator hashes the exact bytes reviewers see without an app-layer import.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

# Keys stripped at the packet root (provenance hashes, the narrative block
# itself, and top-level score anchors). The recursive walk below applies the
# same set at every depth, so a nested copy under a batch or context section
# cannot resurrect an anchor the root strip removed.
_BLIND_PACKET_DROP_KEYS = {
    "blind_packet_sha256",
    "blind_packet_hmac",
    "blind_packet_path",
    "narrative",
    "next_command",
    "prepared_packet_contract",
    "score_snapshot",
    "strict_target",
    "strict_target_progress",
    "subjective_at_target",
    "subjective_defer_meta",
}

# Score-value keys whose *values* are anchors wherever they appear (prior
# strict/overall scores, targets, progress). The bare key ``score`` is
# deliberately absent: packet ``existing_issues[].score`` (detector severity)
# and ``dimension_contexts`` insight ``score`` fields are review context, not
# scorecard anchors, and import coverage never reads them as scores.
_BLIND_SCORE_VALUE_KEYS = {
    "strict_score",
    "overall_score",
    "verified_strict_score",
    "strict_target_score",
    "target_strict_score",
    "target_score",
}

_BLIND_CONFIG_SCORE_HINT_KEYS = {
    "target_strict_score",
    "strict_target_score",
    "target_score",
    "strict_score",
    "objective_score",
    "overall_score",
    "verified_strict_score",
    # Operator-scope agent-steering keys (NW-3): the blind config projection
    # must not carry them either. Defence in depth — ``redacted_review_config``
    # already drops every operator key, but a packet built elsewhere could
    # still embed one.
    "hermes_enabled",
    "hermes_models",
    "transition_messages",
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


def _strip_score_anchors(node: Any) -> Any:
    """Recursively remove score-anchor keys from *node* (dicts and lists).

    NW-2(b): the old transform dropped only eight top-level keys, so nested
    anchors inside ``investigation_batches[]``, ``review_context``,
    ``dimension_contexts`` insights and ``prepared_packet_contract`` leaked
    to the reviewer. The walk drops the anchor set plus the score-value set
    at every depth. Strings are left untouched (a headline mentioning a
    score inside a *kept* section is prose, not a structured anchor; the
    narrative block — the prose carrier — is dropped wholesale).
    """
    if isinstance(node, dict):
        return {
            key: _strip_score_anchors(value)
            for key, value in node.items()
            if key not in _BLIND_PACKET_DROP_KEYS
            and key not in _BLIND_SCORE_VALUE_KEYS
            and str(key) not in _BLIND_PACKET_DROP_KEYS
            and str(key) not in _BLIND_SCORE_VALUE_KEYS
        }
    if isinstance(node, list):
        return [_strip_score_anchors(item) for item in node]
    return node


def _build_blind_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Return a blind-review packet with score anchoring metadata removed."""
    blind = _strip_score_anchors(deepcopy(packet))
    if not isinstance(blind, dict):  # pragma: no cover - packet is a dict
        return {}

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
