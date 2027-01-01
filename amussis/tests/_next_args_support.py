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
        lang=None,
        path=".",
        state=None,
    )
    unknown = set(overrides) - set(vars(namespace))
    if unknown:
        raise TypeError(f"unknown next-command args: {sorted(unknown)}")
    for name, value in overrides.items():
        setattr(namespace, name, value)
    return namespace
