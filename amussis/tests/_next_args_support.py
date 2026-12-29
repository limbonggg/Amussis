"""Shared argparse namespace builder for ``amussis next`` queue tests."""

from __future__ import annotations

import argparse


def next_command_args(**overrides: object) -> argparse.Namespace:
    """Build a minimal ``amussis next`` args namespace with overrides applied."""
    namespace = argparse.Namespace(
        count=1,
        scope=None,
        status="open",
        group="item",
        explain=False,
        cluster=None,
        include_skipped=False,
        output=None,
        format="terminal",
    )
    for name, value in overrides.items():
        setattr(namespace, name, value)
    return namespace
