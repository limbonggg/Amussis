"""Shared move helpers for language plugins."""

from __future__ import annotations


def dedup_replacements(
    replacements: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Deduplicate replacement tuples while preserving order."""
    seen: set[tuple[str, str]] = set()
    result = []
    for pair in replacements:
        if pair not in seen:
            seen.add(pair)
            result.append(pair)
    return result


__all__ = ["dedup_replacements"]
