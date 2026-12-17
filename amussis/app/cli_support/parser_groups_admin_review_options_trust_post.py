"""Trust/attestation and post-processing option groups for review command."""

from __future__ import annotations

import argparse


def _add_trust_options(p_review: argparse.ArgumentParser) -> None:
    g_trust = p_review.add_argument_group("trust & attestation")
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
            "Require --attest and stamp omitted findings in covered "
            "dimensions fixed on the operator's confirmation, instead of "
            "quarantining them. Records unverified "
            "operator_resolve_missing provenance (attestation text, "
            "timestamp, scan_verified=false) and counts them as "
            "operator_resolved, never auto_resolved or agent_import. "
            "Explicitly bypasses the self-reported full-sweep/coverage "
            "gate: without it, confirmation needs a full-sweep import "
            "whose self-reported coverage meets the gate, or the findings "
            "stay 'quarantined'."
        ),
    )
    g_trust.add_argument(
        "--attest",
        type=str,
        default=None,
        help=(
            "Required with --manual-override, --attested-external, "
            "--operator-attested or --resolve-missing: a non-empty statement "
            "of what you did, recorded with the import."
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
