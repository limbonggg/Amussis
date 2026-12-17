"""Trust/attestation and post-processing option groups for review command."""

from __future__ import annotations

import argparse


def _add_trust_options(p_review: argparse.ArgumentParser) -> None:
    g_trust = p_review.add_argument_group("trust & attestation")
    g_trust.add_argument(
        "--init-key",
        action="store_true",
        help=(
            "Generate an operator-scoped review anchor key file outside the "
            "scanned repository (mode 0600) for blind-packet HMAC signing."
        ),
    )
    g_trust.add_argument(
        "--force",
        action="store_true",
        help=(
            "Overwrite an existing operator review anchor key file when used "
            "with --init-key."
        ),
    )
    g_trust.add_argument(
        "--manual-override",
        action="store_true",
        help=(
            "Allow untrusted assessment score imports. Issues always import; "
            "scores require trusted blind provenance unless this override is set."
        ),
    )
    g_trust.add_argument(
        "--attested-external",
        action="store_true",
        help=(
            "Accept external blind-run assessments as durable scores when "
            "paired with --attest and valid blind packet provenance "
            "(intended for cloud Claude subagent workflows)."
        ),
    )
    g_trust.add_argument(
        "--operator-attested",
        action="store_true",
        help=(
            "Apply assessments as durable scores on the operator's explicit "
            "attestation alone, without verified blind-packet provenance — "
            "the recovery path for reviews prepared without "
            "AMUSSIS_REVIEW_ANCHOR_KEY. Requires --attest."
        ),
    )
    g_trust.add_argument(
        "--resolve-missing",
        action="store_true",
        help=(
            "Stamp findings fixed when a covered dimension's re-import no "
            "longer reports them, instead of quarantining them. Without "
            "this flag they are held as 'quarantined' until reopened or "
            "confirmed."
        ),
    )
    g_trust.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required with --manual-override, --attested-external or "
            "--operator-attested: a non-empty statement of what you did, "
            "recorded with the import."
        ),
    )


def _add_postprocessing_options(p_review: argparse.ArgumentParser) -> None:
    g_post = p_review.add_argument_group("post-processing")
    g_post.add_argument(
        "--merge",
        action="store_true",
        help="Merge conceptually duplicate open review issues",
    )
    g_post.add_argument(
        "--similarity",
        type=float,
        default=0.8,
        help="Summary similarity threshold for merge (0-1, default: 0.8)",
    )


__all__ = ["_add_postprocessing_options", "_add_trust_options"]
