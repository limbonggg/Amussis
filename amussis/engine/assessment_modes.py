"""Assessment-import mode vocabulary shared by every permission check.

A mode decides whether an imported assessment may move durable scores or
queue state. One leaf module outside the private state/plan/queue packages
means a new trusted mode (or a rename) lands in one place without becoming a
new facade bypass.
"""

from __future__ import annotations

TRUSTED_ASSESSMENT_MODES = frozenset(
    {"trusted_internal", "attested_external", "operator_attested"}
)
"""Import modes whose assessment updates durable state."""

VERIFIED_REVIEW_PROVENANCE_MODES = frozenset(
    {"attested_external", "trusted_internal"}
)
"""Review provenance modes that satisfy the certified review policy.

Operator attestation is durable but unverified: it never makes a subjective
assessment certified evidence on its own.
"""

_PROVENANCE_LABELS = {
    "attested_external": "verified_blind_packet",
    "trusted_internal": "trusted_internal",
    "operator_attested": "operator_attested_unverified",
    "manual_override": "self_declared",
    "holistic": "self_declared",
    "per_file": "self_declared",
    "issues_only": "none",
    "none": "none",
}


def assessment_provenance_label(mode: object) -> str:
    """Return the stable machine provenance label for an assessment mode."""
    text = str(mode) if isinstance(mode, str) else ""
    return _PROVENANCE_LABELS.get(text, "unknown")


def is_verified_review_mode(mode: object) -> bool:
    """Whether *mode* satisfies the default certified-review provenance bar."""
    return isinstance(mode, str) and mode in VERIFIED_REVIEW_PROVENANCE_MODES


__all__ = [
    "TRUSTED_ASSESSMENT_MODES",
    "VERIFIED_REVIEW_PROVENANCE_MODES",
    "assessment_provenance_label",
    "is_verified_review_mode",
]
