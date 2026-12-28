"""Shared review-hook fixtures and API-surface helpers for language plugins."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

STANDARD_HOLISTIC_REVIEW_DIMENSIONS: tuple[str, ...] = (
    "cross_module_architecture",
    "error_consistency",
    "abstraction_fitness",
    "test_strategy",
    "design_coherence",
)

REVIEW_HOOK_EXPORTS: tuple[str, ...] = (
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_MIXED_EXTENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "REVIEW_GUIDANCE",
    "api_surface",
    "module_patterns",
)


def _bind_module(fn: Callable[..., Any], module_name: str | None) -> None:
    if module_name is not None:
        fn.__module__ = module_name


def make_module_patterns_extractor(
    pattern: re.Pattern[str],
    *,
    module_name: str | None = None,
) -> Callable[[str], list[str]]:
    """Build a ``module_patterns`` review hook from a dependency regex."""

    def module_patterns(content: str) -> list[str]:
        """Extract module-level dependency specs for review context."""
        return [match.group(1) for match in pattern.finditer(content)]

    _bind_module(module_patterns, module_name)
    return module_patterns


def make_public_api_collector(
    type_pattern: re.Pattern[str],
    function_pattern: re.Pattern[str],
    *,
    module_name: str | None = None,
) -> Callable[[dict[str, str]], dict[str, list[str]]]:
    """Build an ``api_surface`` review hook from type/function regexes."""

    def api_surface(file_contents: dict[str, str]) -> dict[str, list[str]]:
        """Build minimal API-surface summary from parsed source files."""
        return collect_public_api(
            file_contents,
            type_pattern=type_pattern,
            function_pattern=function_pattern,
        )

    _bind_module(api_surface, module_name)
    return api_surface


def collect_public_api(
    file_contents: dict[str, str],
    *,
    type_pattern: re.Pattern[str],
    function_pattern: re.Pattern[str],
) -> dict[str, list[str]]:
    """Collect sorted non-private type and function names across files."""
    public_types: set[str] = set()
    public_functions: set[str] = set()
    for content in file_contents.values():
        for match in type_pattern.finditer(content):
            name = match.group(1)
            if not name.startswith("_"):
                public_types.add(name)
        for match in function_pattern.finditer(content):
            name = match.group(1)
            if not name.startswith("_"):
                public_functions.add(name)

    return {
        "public_types": sorted(public_types),
        "public_functions": sorted(public_functions),
    }


__all__ = [
    "REVIEW_HOOK_EXPORTS",
    "STANDARD_HOLISTIC_REVIEW_DIMENSIONS",
    "collect_public_api",
    "make_module_patterns_extractor",
    "make_public_api_collector",
]
