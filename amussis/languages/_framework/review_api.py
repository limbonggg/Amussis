"""Shared helpers for language review hooks."""

from __future__ import annotations

import re

from amussis.base.discovery.file_paths import rel_to_project


def sync_async_mix(
    file_contents: dict[str, str],
    sync_pattern: re.Pattern[str],
    async_pattern: re.Pattern[str],
) -> dict[str, list[str]]:
    """Return files mixing sync and async public APIs, capped at 20."""
    mixed: list[str] = []
    for filepath, content in file_contents.items():
        if not sync_pattern.search(content):
            continue
        if async_pattern.search(content):
            mixed.append(rel_to_project(filepath))
    if not mixed:
        return {}
    return {"sync_async_mix": mixed[:20]}
