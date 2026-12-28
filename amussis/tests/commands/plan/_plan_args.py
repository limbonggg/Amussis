"""Shared argparse namespace builders for plan command tests."""

from __future__ import annotations

import argparse


def plan_args(*, default_patterns: list[str], **overrides: object) -> argparse.Namespace:
    """Build a resolve-command Namespace with the shared plan flag defaults."""
    defaults: dict[str, object] = {
        "patterns": default_patterns,
        "attest": None,
        "note": None,
        "confirm": False,
        "force_resolve": False,
        "state": None,
        "lang": None,
        "path": None,
        "exclude": None,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)
