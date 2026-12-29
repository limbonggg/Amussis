"""Shared helpers for parser group direct tests."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any


def parse_command(
    add_parser: Callable[[Any], None], argv: list[str]
) -> argparse.Namespace:
    """Register *add_parser* on a fresh root parser and parse *argv*."""
    parser = argparse.ArgumentParser(prog="amussis")
    sub = parser.add_subparsers(dest="command")
    add_parser(sub)
    return parser.parse_args(argv)


__all__ = ["parse_command"]
