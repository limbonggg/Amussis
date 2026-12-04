"""Tiny English pluralization for terminal output.

Deliberately small: the default plural is the singular plus ``s``, and every
irregular noun passes its plural explicitly. That keeps the helper predictable
at call sites that already know the noun, instead of an inflection rule that
mangles a domain word. ``1 file`` and ``3 files`` never coexist with
``1 files`` again.
"""

from __future__ import annotations

__all__ = ["plural_word", "pluralize"]


def plural_word(count: int, singular: str, plural: str | None = None) -> str:
    """Return ``singular`` for exactly one, else the plural form."""
    if count == 1:
        return singular
    if plural is not None:
        return plural
    return f"{singular}s"


def pluralize(count: int, singular: str, plural: str | None = None) -> str:
    """Return the count and its word, ``"1 file"`` or ``"3 files"``."""
    return f"{count} {plural_word(count, singular, plural)}"
