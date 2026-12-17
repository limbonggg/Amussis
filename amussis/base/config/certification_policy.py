"""Certification policy vocabulary and config resolution.

``certification_policy`` is an operator-scoped, attested decision:
``certified`` (default) requires complete mechanical and verified subjective
evidence, while ``mechanical-only`` lets subjective review gaps become
advisory for the target gate without claiming the repository is certified.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .target_score import (
    DEFAULT_TARGET_STRICT_SCORE,
    MAX_TARGET_STRICT_SCORE,
    MIN_TARGET_STRICT_SCORE,
)

DEFAULT_CERTIFICATION_POLICY = "certified"
MECHANICAL_ONLY_CERTIFICATION_POLICY = "mechanical-only"
CERTIFICATION_POLICIES: tuple[str, ...] = (
    DEFAULT_CERTIFICATION_POLICY,
    MECHANICAL_ONLY_CERTIFICATION_POLICY,
)


def is_certification_policy(value: object) -> bool:
    """Whether *value* is one of the supported certification policies."""
    return isinstance(value, str) and value in CERTIFICATION_POLICIES


def validate_certification_policy(raw: str) -> str:
    """Normalize a CLI/config policy spelling or raise ``ValueError``."""
    value = raw.strip() if isinstance(raw, str) else raw
    if not is_certification_policy(value):
        raise ValueError(
            "Expected certification_policy to be one of "
            f"{', '.join(CERTIFICATION_POLICIES)}, got: {raw}"
        )
    return str(value)


def resolve_certification_policy(
    config: Mapping[str, Any] | None,
) -> tuple[str, str | None]:
    """Resolve the configured policy with a warn-and-fallback for bad values."""
    raw: object = DEFAULT_CERTIFICATION_POLICY
    if isinstance(config, Mapping):
        raw = config.get("certification_policy", DEFAULT_CERTIFICATION_POLICY)
    value = raw.strip() if isinstance(raw, str) else raw
    if is_certification_policy(value):
        return str(value), None
    return (
        DEFAULT_CERTIFICATION_POLICY,
        (
            f"Invalid config `certification_policy={raw!r}`; expected one of "
            f"{', '.join(CERTIFICATION_POLICIES)}; using "
            f"{DEFAULT_CERTIFICATION_POLICY}"
        ),
    )


def resolve_target_strict_score(
    config: Mapping[str, Any] | None,
) -> tuple[int, str | None]:
    """Resolve strict-score target from config with bounded fallback."""
    raw_target: object = DEFAULT_TARGET_STRICT_SCORE
    if isinstance(config, Mapping):
        raw_target = config.get("target_strict_score", DEFAULT_TARGET_STRICT_SCORE)
    if isinstance(raw_target, bool) or not isinstance(
        raw_target, (int, float, str)
    ):
        return (
            int(DEFAULT_TARGET_STRICT_SCORE),
            (
                f"Invalid config `target_strict_score={raw_target!r}`; using "
                f"{DEFAULT_TARGET_STRICT_SCORE}"
            ),
        )
    try:
        target = int(raw_target)
    except (TypeError, ValueError):
        return (
            int(DEFAULT_TARGET_STRICT_SCORE),
            (
                f"Invalid config `target_strict_score={raw_target!r}`; using "
                f"{DEFAULT_TARGET_STRICT_SCORE}"
            ),
        )
    if target < MIN_TARGET_STRICT_SCORE or target > MAX_TARGET_STRICT_SCORE:
        return (
            int(DEFAULT_TARGET_STRICT_SCORE),
            (
                f"Invalid config `target_strict_score={raw_target!r}`; using "
                f"{DEFAULT_TARGET_STRICT_SCORE}"
            ),
        )
    return target, None


__all__ = [
    "CERTIFICATION_POLICIES",
    "DEFAULT_CERTIFICATION_POLICY",
    "MECHANICAL_ONLY_CERTIFICATION_POLICY",
    "is_certification_policy",
    "resolve_certification_policy",
    "resolve_target_strict_score",
    "validate_certification_policy",
]
