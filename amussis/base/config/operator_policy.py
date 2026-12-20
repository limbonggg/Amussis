"""Operator-scope policy tables: which keys are operator decisions.

Split out of :mod:`amussis.base.config.operator` so the policy census
can grow without the persistence module following it past its size
ratchet. ``operator.py`` re-exports every name below, so the tables
keep one identity wherever they are imported from.
"""

from __future__ import annotations

OPERATOR_SCOPE_KEYS: frozenset[str] = frozenset(
    {
        "trust_plugins",
        "trusted_plugins",
        "trusted_dimension_overlays",
        "commit_pr",
        "exclude",
        "target_strict_score",
        "badge_path",
        "ignore",
        "ignore_metadata",
        "zone_overrides",
        "bandit_skip_tests",
        "large_files_threshold",
        "props_threshold",
        "allow_jscpd_npx",
    }
)

MIGRATION_REFUSED_KEYS: frozenset[str] = OPERATOR_SCOPE_KEYS

ATTESTED_OPERATOR_LEVER_KEYS: frozenset[str] = frozenset(
    {
        "commit_pr",
        "exclude",
        "target_strict_score",
        "badge_path",
        "bandit_skip_tests",
        "large_files_threshold",
        "props_threshold",
        "allow_jscpd_npx",
    }
)

MIGRATION_REFUSED_REMEDIES: dict[str, str] = {
    "trust_plugins": "`amussis plugins trust <path>`",
    "trusted_plugins": "`amussis plugins trust <path>`",
    "trusted_dimension_overlays": "`amussis review --trust-dimensions <path>`",
    "commit_pr": (
        '`amussis config set commit_pr <number> --attest '
        '"<why this PR is the health branch>"`'
    ),
    "exclude": (
        '`amussis exclude <pattern> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "target_strict_score": (
        '`amussis config set target_strict_score <0-100> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "badge_path": (
        '`amussis config set badge_path <path> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "ignore": '`amussis suppress <pattern> --attest "<anti-gaming attestation>"`',
    "ignore_metadata": (
        '`amussis suppress <pattern> --attest "<anti-gaming attestation>"`'
    ),
    "zone_overrides": (
        "`amussis zone set <file> <zone>` records this project's override "
        '(a finding-removing zone requires `--attest "<anti-gaming '
        'attestation>"`); `amussis zone adopt <file>` moves one legacy/global '
        "entry into this project; `amussis zone clear --global <file>` removes "
        "one global entry for every project"
    ),
    "bandit_skip_tests": (
        '`amussis config set bandit_skip_tests B104 --attest '
        '"<anti-gaming attestation>"`'
    ),
    "large_files_threshold": (
        '`amussis config set large_files_threshold <lines> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "props_threshold": (
        '`amussis config set props_threshold <count> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "allow_jscpd_npx": (
        '`amussis config set allow_jscpd_npx true --attest '
        '"<anti-gaming attestation>"`'
    ),
}

__all__ = [
    "ATTESTED_OPERATOR_LEVER_KEYS",
    "MIGRATION_REFUSED_KEYS",
    "MIGRATION_REFUSED_REMEDIES",
    "OPERATOR_SCOPE_KEYS",
]
