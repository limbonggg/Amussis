"""State access helpers for review import workflows."""

from __future__ import annotations

from amussis.engine._state.schema import StateModel


def ensure_review_file_cache(state: StateModel) -> dict[str, object]:
    """Access ``state["review_cache"]["files"]``, creating if absent."""
    cache = state.setdefault("review_cache", {})
    if not isinstance(cache, dict):
        cache = state["review_cache"] = {}
    files = cache.setdefault("files", {})
    if not isinstance(files, dict):
        files = cache["files"] = {}
    return files


def ensure_lang_potentials(state: StateModel, lang_name: str) -> dict[str, object]:
    """Access ``state["potentials"][lang_name]``, creating if absent."""
    potentials = state.setdefault("potentials", {})
    if not isinstance(potentials, dict):
        potentials = state["potentials"] = {}
    entry = potentials.setdefault(lang_name, {})
    if not isinstance(entry, dict):
        entry = potentials[lang_name] = {}
    return entry


__all__ = ["ensure_lang_potentials", "ensure_review_file_cache"]
