"""Retrospective-packet contamination checks for review imports."""

from __future__ import annotations

from amussis.intelligence.review.blind_packet import history_carried_verdicts
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
)
from amussis.intelligence.review.packet.policy import (
    PACKET_MODE_RETROSPECTIVE,
    packet_import_mode_message,
)


def _retrospective_contamination_errors(
    issues_data: NormalizedReviewImportPayload,
    *,
    drift_packet: object = None,
) -> list[str]:
    """Refuse attested-external when the reviewed packet carried history.

    The flag comes from the retained packet, never from a payload-declared
    boolean a contaminated submission could omit. Key presence or the mode
    flag alone proves nothing: only a payload that actually holds prior
    verdicts is contamination, plus the blind packet's carried boolean or
    its explicit retrospective packet label.
    """
    contaminated = False
    if isinstance(drift_packet, dict):
        if history_carried_verdicts(drift_packet.get("historical_review_issues")):
            contaminated = True
        if drift_packet.get("retrospective_context") is True:
            contaminated = True
        if drift_packet.get("review_packet_mode") == PACKET_MODE_RETROSPECTIVE:
            contaminated = True
    if contaminated:
        return [
            "--attested-external refused: the reviewed packet carried "
            "retrospective history, so the review was not blind. "
            + packet_import_mode_message(prior_verdicts=True)
            + " Re-prepare with --no-retrospective for a blind review, or "
            "use --operator-attested to vouch for it explicitly."
        ]
    return []


__all__ = ["_retrospective_contamination_errors"]
