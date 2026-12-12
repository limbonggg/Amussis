"""State access helpers for review import workflows."""

from __future__ import annotations

from typing import Any

from amussis.engine.contracts.state_types import StateModel


def ensure_review_file_cache(state: StateModel) -> dict[str, Any]:
    """Access ``state["review_cache"]["files"]``, creating if absent."""
    raw_cache: object = state.get("review_cache")
    if not isinstance(raw_cache, dict):
        state["review_cache"] = {}
    cache = state.setdefault("review_cache", {})
    raw_files: object = cache.get("files")
    if not isinstance(raw_files, dict):
        cache["files"] = {}
    files = cache.setdefault("files", {})
    return files


def ensure_lang_potentials(state: StateModel, lang_name: str) -> dict[str, Any]:
    """Access ``state["potentials"][lang_name]``, creating if absent."""
    potentials: object = state.setdefault("potentials", {})
    if not isinstance(potentials, dict):
        potentials = {}
        state["potentials"] = potentials
    entry: object = potentials.setdefault(lang_name, {})
    if not isinstance(entry, dict):
        entry = {}
        potentials[lang_name] = entry
    return entry


__all__ = ["ensure_lang_potentials", "ensure_review_file_cache"]
