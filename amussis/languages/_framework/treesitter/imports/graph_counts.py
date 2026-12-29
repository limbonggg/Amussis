"""Dependency-graph node count finalization shared by graph builders."""

from __future__ import annotations

from typing import Any


def finalize_graph_counts(graph: dict[str, dict[str, Any]]) -> None:
    """Populate dependency-graph node counts from their edge sets."""
    for data in graph.values():
        data["import_count"] = len(data["imports"])
        data["importer_count"] = len(data["importers"])


__all__ = ["finalize_graph_counts"]
