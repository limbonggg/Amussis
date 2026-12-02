"""Shared tree-sitter spec types."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from amussis.base.exception_sets import GrammarUnavailable


@dataclass(frozen=True)
class TreeSitterLangSpec:
    """Per-language tree-sitter configuration."""

    grammar: str
    function_query: str
    comment_node_types: frozenset[str]
    string_node_types: frozenset[str] = frozenset()

    import_query: str = ""
    resolve_import: Callable[[str, str, str], str | None] | None = None

    implicit_import_uses: tuple[tuple[str, str], ...] = ()

    import_binding: Callable[[Any], Any | None] | None = None

    import_name_variants: Callable[[str], list[str]] | None = None

    class_query: str = ""

    implicit_import_names: frozenset[str] = frozenset()

    log_patterns: tuple[str, ...] = (
        r"^\s*(?:fmt\.Print|log\.)",
        r"^\s*(?:println!|eprintln!|dbg!)",
        r"^\s*(?:puts |p |pp )",
        r"^\s*(?:print\(|NSLog)",
        r"^\s*(?:System\.out\.|Logger\.)",
        r"^\s*console\.",
    )


__all__ = ["GrammarUnavailable", "TreeSitterLangSpec"]
