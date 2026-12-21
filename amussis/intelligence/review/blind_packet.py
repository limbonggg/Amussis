"""Blind-review packet construction shared by app runners and intelligence.

Pure transform only. The blind packet is an **allowlist**
transform — constructed from explicit safe sections — not a denylist.
The old denylist dropped score keys at every depth but passed nested
anchors verbatim: prior-reviewer ``dimension_contexts`` rationale text,
``historical_review_issues`` + per-batch ``historical_issue_focus``,
``review_context.existing_issues``, ``scan_evidence``-derived hotspot
counts, per-batch finding counts, and defer metadata all reached the
"blind" reviewer. A future score-bearing section now fails closed by
default: unlisted sections do not ship. The recursive anchor strip
remains as defence-in-depth inside the allowed sections. Retrospective
history is excluded here entirely; it lives only in the non-blind
full packet (``query.json``) — see :func:`split_retrospective_payload`.
Lives beside the packet core so the coordinator hashes the exact bytes
reviewers see without an app-layer import.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from amussis.intelligence.review.packet.policy import (
    PACKET_MODE_RETROSPECTIVE,
    label_packet_import_modes,
)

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
}

_BLIND_PACKET_REFERENCE = "this blind packet"

# Allowlist: the only top-level sections a blind packet may
# carry. Anything else — narrative, score_snapshot, dimension_contexts,
# historical_review_issues, prepared_packet_contract, next_command,
# blind_packet_* provenance, or any future section — is excluded by
# construction. ``config`` is included only after sanitization.
_BLIND_ALLOWED_ROOT_KEYS = frozenset(
    {
        "command",
        "mode",
        "language",
        "dimensions",
        "dimension_prompts",
        "lang_guidance",
        "holistic_context",
        "review_context",
        "system_prompt",
        "total_files",
        "workflow",
        "invalid_dimensions",
        "investigation_batches",
        "config",
        # Safe metadata only: these fields contain no review verdicts.
        "review_packet_mode",
        "supported_import_modes",
    }
)

# Sections inside holistic_context that derive from scan evidence
# (open-issue hotspots, signal density, systemic patterns). Excluded
# from the blind copy; the file-derived sections (architecture,
# coupling structure, conventions, ...) stay.
_BLIND_HOLISTIC_DROP_KEYS = {"scan_evidence"}

# Subsection keys ``_enrich_sections_from_evidence`` copies out of
# ``scan_evidence`` into the file-derived holistic sections (abstractions,
# errors, coupling, dependencies, conventions, structure). Dropping only
# the ``scan_evidence`` root would leave these copies — open-issue
# hotspots and counts — inside otherwise-allowed sections.
_BLIND_EVIDENCE_DERIVED_KEYS = {
    "complexity_hotspots",
    "exception_hotspots",
    "mutable_globals",
    "boundary_violations",
    "deferred_import_density",
    "duplicate_clusters",
    "naming_drift",
    "flat_dir_issues",
}


def _drop_named_keys(node: Any, keys: set[str]) -> None:
    """Delete *keys* from every dict under *node*, in place."""
    if isinstance(node, dict):
        for key in list(node):
            if str(key) in keys:
                del node[key]
            else:
                _drop_named_keys(node[key], keys)
    elif isinstance(node, list):
        for item in node:
            _drop_named_keys(item, keys)

# Sections inside review_context that name prior verdicts. The
# file-derived convention sections stay.
_BLIND_REVIEW_CONTEXT_DROP_KEYS = {"existing_issues"}

# Per-batch keys that anchor: open-finding counts, deferral cycles,
# retrospective focus slices, merged dimension-context rationale, and
# the scored-packet persona prompt block (personas are prepare-time
# attention shaping for the *scored* packet; the blind reviewer gets
# the rubric, not a prior-cycle lens). Evidence lists and concern
# signals (mechanical, current-tree) stay.
_BLIND_BATCH_DROP_KEYS = {
    "judgment_finding_counts",
    "mechanical_finding_counts",
    "subjective_defer_meta",
    "historical_issue_focus",
    "dimension_contexts",
    "persona",
    "concern_signal_count",
    "concern_signals_dropped",
}


def _allowlisted_batch(batch: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in batch.items()
        if key not in _BLIND_BATCH_DROP_KEYS
    }


def split_retrospective_payload(
    packet: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split *packet* into (blind-safe, retrospective-only) payloads.

    Retrospective history never enters a blind packet. Returns
    the packet minus ``historical_review_issues`` and per-batch
    ``historical_issue_focus`` (the blind-safe half), and the extracted
    retrospective payload under ``"retrospective"``. The second half stays
    only in the non-blind full packet (``query.json``); the blind builder
    discards it, and attested-external imports refuse when the reviewed
    packet carried it (see importing/policy.py).
    """
    import copy as _copy

    blind_safe = _copy.deepcopy(packet)
    retrospective: dict[str, Any] = {}
    history = blind_safe.pop("historical_review_issues", None)
    if history is not None:
        retrospective["historical_review_issues"] = history
    batches = blind_safe.get("investigation_batches")
    if isinstance(batches, list):
        focus_items: list[Any] = []
        for batch in batches:
            if isinstance(batch, dict) and "historical_issue_focus" in batch:
                focus_items.append(batch.pop("historical_issue_focus"))
        if focus_items:
            retrospective["historical_issue_focus"] = focus_items
    return blind_safe, retrospective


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

    The old transform dropped only eight top-level keys, so nested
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


def history_carried_verdicts(history: object) -> bool:
    """Whether a history payload actually holds prior review verdicts.

    ``--retrospective`` is the default, and prepare always attaches a history
    payload - even an empty one (``total_review_issues: 0``, no recent
    issues). Key presence therefore cannot mean contamination; content can.
    """
    if not isinstance(history, dict):
        return history is not None
    recent = history.get("recent_issues")
    if isinstance(recent, list) and recent:
        return True
    summary = history.get("summary")
    if isinstance(summary, dict):
        total = summary.get("total_review_issues")
        if isinstance(total, int) and not isinstance(total, bool):
            return total > 0
    return False


def _packet_carried_retrospective(packet: dict[str, Any]) -> bool:
    """Whether the packet was prepared with prior-verdict history.

    The full packet's ``prepared_packet_contract`` is stripped by the blind
    transform, so a blind packet built from a retrospective prepare could not
    be told apart from a clean one - which made the attested-external refusal
    in the import path structurally unreachable. The boolean is carried
    forward without the history itself when the history held real verdicts.
    An empty retrospective payload is not contamination; an explicit
    retrospective packet label is also honored so relabelled packets fail
    closed rather than bypassing the import gate.
    """
    return (
        history_carried_verdicts(packet.get("historical_review_issues"))
        or packet.get("retrospective_context") is True
        or packet.get("review_packet_mode") == PACKET_MODE_RETROSPECTIVE
    )


def _build_blind_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Return a blind-review packet built from the allowlist.

    Construction is allowlist-first: only ``_BLIND_ALLOWED_ROOT_KEYS``
    sections ship, prior-verdict subsections are dropped
    (``scan_evidence``, ``review_context.existing_issues``, per-batch
    counts/focus/contexts/persona), and the recursive anchor strip then
    runs defence-in-depth inside what remains. A future score-bearing
    section fails closed — unlisted means unshipped.
    """
    # Retrospective history never enters a blind packet; the
    # separate-artifact split is exposed for callers that persist it.
    # Whether it was injected at all is kept as one boolean - it names no
    # prior verdict, and the import door needs it to refuse a blind
    # attestation for a review that was not blind.
    retrospective_carried = _packet_carried_retrospective(packet)
    blind_safe, _retrospective = split_retrospective_payload(packet)
    blind = _strip_score_anchors(deepcopy(blind_safe))
    if not isinstance(blind, dict):  # pragma: no cover - packet is a dict
        return {}
    blind = {
        key: value for key, value in blind.items() if key in _BLIND_ALLOWED_ROOT_KEYS
    }
    if retrospective_carried:
        blind["retrospective_context"] = True
    label_packet_import_modes(blind, prior_verdicts=retrospective_carried)

    holistic = blind.get("holistic_context")
    if isinstance(holistic, dict):
        for drop_key in _BLIND_HOLISTIC_DROP_KEYS:
            holistic.pop(drop_key, None)
        _drop_named_keys(holistic, _BLIND_EVIDENCE_DERIVED_KEYS)
    review_context = blind.get("review_context")
    if isinstance(review_context, dict):
        for drop_key in _BLIND_REVIEW_CONTEXT_DROP_KEYS:
            review_context.pop(drop_key, None)
    batches = blind.get("investigation_batches")
    if isinstance(batches, list):
        blind["investigation_batches"] = [
            _allowlisted_batch(batch) if isinstance(batch, dict) else batch
            for batch in batches
        ]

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


__all__ = [
    "blind_workflow",
    "build_blind_packet",
    "split_retrospective_payload",
]
