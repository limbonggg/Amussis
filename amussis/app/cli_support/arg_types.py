"""argparse ``type=`` validators for the numeric flags every parser group shares.

A zero or negative count is never an error at the renderer, because each
renderer *uses* it: ``show``/``detect`` slice with the value
(``sorted_files[:top]``), ``plan queue`` compares it (``if top > 0``), and
``plan commit-log history`` negates it (``commit_log[-top:]``).  Observed on a
real corpus before these validators existed::

    amussis detect unused --top 0   ->  "Unused symbols: 1098" + empty table, exit 0
    amussis detect unused --top -1  ->  one file group silently dropped, exit 0
    amussis plan queue --top -1     ->  byte-identical to --top 0 ("show all"), exit 0
    amussis tree --depth -1         ->  renders the root only, exit 0

So a bad value produced confident wrong output rather than a refusal.  Parsing
is the only layer that still sees what the user typed, and refusing there gives
every command the same exit code (2) and the same message shape for free.
"""

from __future__ import annotations

import argparse

__all__ = ["non_negative_int", "positive_int"]


def _parse_integer(raw: str) -> int:
    """Convert *raw* to ``int``, keeping the refusal free of parser internals.

    Letting ``int()``'s ``ValueError`` escape would make argparse print
    ``invalid positive_int value: 'banana'`` -- the function's name, which
    tells the operator nothing.  ``ArgumentTypeError`` is the hook argparse
    formats as ``argument --depth: <this message>`` instead.
    """
    try:
        return int(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected an integer, got {raw!r}"
        ) from None


def positive_int(raw: str) -> int:
    """argparse ``type=`` for a count that must be >= 1.

    Zero and negative values ask for fewer than one item, which every renderer
    reads as something other than "nothing" -- so they are refused as the usage
    errors they are.
    """
    value = _parse_integer(raw)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be >= 1, got {value}")
    return value


def non_negative_int(raw: str) -> int:
    """argparse ``type=`` for a count where zero is a documented value.

    "0 = all" (``plan queue --top``) and "0 = hide nothing" (``tree --min-loc``)
    are real settings; only negatives are meaningless.
    """
    value = _parse_integer(raw)
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {value}")
    return value
