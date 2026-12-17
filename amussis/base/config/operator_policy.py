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
        "exclude",
        "target_strict_score",
        "certification_policy",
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
        "exclude",
        "target_strict_score",
        "certification_policy",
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
    "exclude": (
        '`amussis exclude <pattern> --attest "<non-empty attestation>"`'
    ),
    "target_strict_score": (
        '`amussis config set target_strict_score <0-100> --attest '
        '"<non-empty attestation>"`'
    ),
    "certification_policy": (
        '`amussis config set certification_policy <certified|mechanical-only> '
        '--attest "<non-empty attestation>"`'
    ),
    "badge_path": (
        '`amussis config set badge_path <path> --attest '
        '"<non-empty attestation>"`'
    ),
    "ignore": '`amussis suppress <pattern> --attest "<non-empty attestation>"`',
    "ignore_metadata": (
        '`amussis suppress <pattern> --attest "<non-empty attestation>"`'
    ),
    "zone_overrides": (
        "`amussis zone set <file> <zone>` records this project's override "
        '(a finding-removing zone requires `--attest "<non-empty '
        'attestation>"`); `amussis zone adopt <file>` moves one legacy/global '
        "entry into this project; `amussis zone clear --global <file>` removes "
        "one global entry for every project"
    ),
    "bandit_skip_tests": (
        '`amussis config set bandit_skip_tests B104 --attest '
        '"<non-empty attestation>"`'
    ),
    "large_files_threshold": (
        '`amussis config set large_files_threshold <lines> --attest '
        '"<non-empty attestation>"`'
    ),
    "props_threshold": (
        '`amussis config set props_threshold <count> --attest '
        '"<non-empty attestation>"`'
    ),
    "allow_jscpd_npx": (
        '`amussis config set allow_jscpd_npx true --attest '
        '"<non-empty attestation>"`'
    ),
}

__all__ = [
    "ATTESTED_OPERATOR_LEVER_KEYS",
    "MIGRATION_REFUSED_KEYS",
    "MIGRATION_REFUSED_REMEDIES",
    "OPERATOR_SCOPE_KEYS",
]
