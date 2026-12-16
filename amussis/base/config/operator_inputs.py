"""Typed reads for operator-scoped detector inputs.

Security and boilerplate caches fingerprint the effective operator values;
the Python detector reads the same parsed values, so both sides share one
reader instead of drifting into two parsers.
"""

from __future__ import annotations

from typing import Any


def _operator_overrides() -> dict[str, Any]:
    from amussis.base.config.operator import operator_scope_overrides

    return operator_scope_overrides()


def bandit_skip_tests_override() -> list[str] | None:
    """Return the operator-scoped ``bandit_skip_tests`` list or ``None``."""
    raw = _operator_overrides().get("bandit_skip_tests")
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return raw
    return None


def allow_jscpd_npx_override() -> bool:
    """Return whether the operator allowed the pinned npx jscpd fallback."""
    return _operator_overrides().get("allow_jscpd_npx") is True


__all__ = ["allow_jscpd_npx_override", "bandit_skip_tests_override"]
