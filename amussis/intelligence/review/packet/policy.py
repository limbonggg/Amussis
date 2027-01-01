"""Shared review packet policy helpers.

Review preparation and batch assembly share config-redaction and
batch-file-limit coercion through this module so the limits cannot drift.
"""

from __future__ import annotations

import os
from typing import Any

from amussis.base.config import OPERATOR_SCOPE_KEYS  # noqa: E402
from amussis.base.config.anchor_key import (
    MIN_REVIEW_ANCHOR_KEY_LENGTH,
    read_operator_anchor_key,
)

DEFAULT_REVIEW_BATCH_MAX_FILES = 80

REVIEW_ANCHOR_ENV = "AMUSSIS_REVIEW_ANCHOR_KEY"

PACKET_MODE_BLIND = "blind"
PACKET_MODE_RETROSPECTIVE = "retrospective"

_IMPORT_MODE_LABELS = {
    "issues_only": "issues-only (--import)",
    "manual_override": "--manual-override",
    "operator_attested": "--operator-attested",
    "attested_external": "--attested-external",
}


def review_anchor_key() -> bytes | None:
    """Return the operator's blind-packet HMAC key, or ``None`` when unusable.

    Checks ``AMUSSIS_REVIEW_ANCHOR_KEY`` first, then falls back to the
    operator-scoped key file outside the scanned repo (``review --init-key``).
    """
    value = os.environ.get(REVIEW_ANCHOR_ENV, "").strip()
    if value:
        return (
            value.encode() if len(value) >= MIN_REVIEW_ANCHOR_KEY_LENGTH else None
        )
    return read_operator_anchor_key()


def supported_import_modes(
    *, prior_verdicts: bool, anchor_available: bool | None = None
) -> tuple[str, ...]:
    """Return CLI import modes compatible with the packet's review context.

    Retrospective history is stripped from the reviewer-visible packet, but
    its presence still makes an attested blind review dishonest. Empty
    history remains compatible with attested-external import, as it is not a
    prior verdict. Attested-external is advertised only when an anchor key is
    available to authenticate the blind packet's HMAC provenance at import.
    """
    modes = ["issues_only", "manual_override", "operator_attested"]
    ready = (
        review_anchor_key() is not None
        if anchor_available is None
        else anchor_available
    )
    if not prior_verdicts and ready:
        modes.append("attested_external")
    return tuple(modes)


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


def packet_carries_retrospective(packet: dict[str, Any]) -> bool:
    """Whether a full or blind packet carries prior-review contamination."""
    return (
        history_carried_verdicts(packet.get("historical_review_issues"))
        or packet.get("retrospective_context") is True
        or packet.get("review_packet_mode") == PACKET_MODE_RETROSPECTIVE
    )


def label_packet_mode(
    packet: dict[str, Any], *, prior_verdicts: bool
) -> None:
    """Attach the deterministic review-context label to a packet.

    Import-mode capability depends on the operator environment (whether an
    anchor key is available), so it is computed when the prepare summary is
    printed rather than persisted into packet bytes whose SHA/HMAC must stay
    reproducible across shells.
    """
    packet["review_packet_mode"] = (
        PACKET_MODE_RETROSPECTIVE if prior_verdicts else PACKET_MODE_BLIND
    )


def packet_import_mode_message(*, prior_verdicts: bool) -> str:
    """Explain the import paths supported by the prepared packet."""
    mode_text = ", ".join(
        _IMPORT_MODE_LABELS[mode]
        for mode in supported_import_modes(prior_verdicts=prior_verdicts)
    )
    if prior_verdicts:
        return (
            f"Packet import compatibility: {mode_text} are supported; "
            "--attested-external requires a blind packet prepared with "
            "--no-retrospective."
        )
    return (
        f"Packet import compatibility: {mode_text} are supported; "
        "--attested-external requires its attestation and valid blind "
        "provenance with an anchor key."
    )


def redacted_review_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Return review packet config with blind-assessment keys removed.

    Two separate concerns, both of which must be enforced here because the
    packet ships its own ``config`` and therefore bypasses
    :func:`write_query`'s sanitisation:

    1. ``target_strict_score`` is a score hint and would bias the reviewer.
    2. Operator-scoped keys must never reach a packet. ``trusted_plugins``
       carries the absolute path and sha256 of every plugin the operator
       approved on any project, and ``badge_path`` is an absolute path on the
       operator's machine. Packets are written into the scanned tree.
    """
    if not isinstance(config, dict):
        return {}
    return {
        key: value
        for key, value in config.items()
        if key != "target_strict_score" and key not in OPERATOR_SCOPE_KEYS
    }


def coerce_review_batch_file_limit(config: dict[str, Any] | None) -> int | None:
    """Resolve per-batch review file cap from config (0/negative => unlimited)."""
    raw = (config or {}).get("review_batch_max_files", DEFAULT_REVIEW_BATCH_MAX_FILES)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_REVIEW_BATCH_MAX_FILES
    return value if value > 0 else None
