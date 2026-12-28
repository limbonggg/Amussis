"""Shared assertions for tree-sitter dependency-graph tests."""

from __future__ import annotations


def assert_single_edge_between_first_two(graph: dict, keys: list[str]) -> None:
    """Assert *keys* form a two-file graph with one edge from first to second."""
    assert set(graph) == set(keys)
    assert graph[keys[0]]["imports"] == {keys[1]}
    assert graph[keys[1]]["importers"] == {keys[0]}
    assert graph[keys[0]]["import_count"] == 1
    assert graph[keys[1]]["importer_count"] == 1
