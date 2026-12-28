"""Shared review-preflight args builder for terminal-echo tests."""

from __future__ import annotations

from types import SimpleNamespace


def preflight_args(
    *, run_batches: bool = False, **overrides: object
) -> SimpleNamespace:
    """Build the preflight args namespace; *overrides* replace defaults."""
    defaults: dict[str, object] = {
        "force_review_rerun": False,
        "dimensions": None,
        "run_batches": run_batches,
        "external_start": False,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)
