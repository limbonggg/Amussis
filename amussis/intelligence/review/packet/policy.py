"""Shared review packet policy helpers.

Both ``prepare.py`` and ``batch.py`` need the same config-redaction and
batch-file-limit coercion.  Extracting them here prevents drift.
"""

from __future__ import annotations

from typing import Any

from amussis.base.config import OPERATOR_SCOPE_KEYS  # noqa: E402

DEFAULT_REVIEW_BATCH_MAX_FILES = 80

PACKET_MODE_BLIND = "blind"
PACKET_MODE_RETROSPECTIVE = "retrospective"

_IMPORT_MODE_LABELS = {
    "issues_only": "issues-only (--import)",
    "manual_override": "--manual-override",
    "operator_attested": "--operator-attested",
    "attested_external": "--attested-external",
}


def supported_import_modes(*, prior_verdicts: bool) -> tuple[str, ...]:
    """Return CLI import modes compatible with the packet's review context.

    Retrospective history is stripped from the reviewer-visible packet, but
    its presence still makes an attested blind review dishonest. Empty
    history remains compatible with attested-external import, as it is not a
    prior verdict.
    """
    modes = ["issues_only", "manual_override", "operator_attested"]
    if not prior_verdicts:
        modes.append("attested_external")
    return tuple(modes)


def label_packet_import_modes(
    packet: dict[str, Any], *, prior_verdicts: bool
) -> None:
    """Attach safe, reviewer-visible context and import compatibility labels."""
    packet["review_packet_mode"] = (
        PACKET_MODE_RETROSPECTIVE if prior_verdicts else PACKET_MODE_BLIND
    )
    packet["supported_import_modes"] = list(
        supported_import_modes(prior_verdicts=prior_verdicts)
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
        f"Packet import compatibility: {mode_text} are supported; attested "
        "modes require their attestations and valid blind provenance with "
        "an anchor key."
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
