"""Review guidance hooks for Dart/Flutter."""

from __future__ import annotations

import re

from amussis.languages._framework.review_hooks import (
    REVIEW_HOOK_EXPORTS,
    STANDARD_HOLISTIC_REVIEW_DIMENSIONS,
    make_module_patterns_extractor,
    make_public_api_collector,
)

HOLISTIC_REVIEW_DIMENSIONS: list[str] = list(STANDARD_HOLISTIC_REVIEW_DIMENSIONS)

REVIEW_GUIDANCE = {
    "patterns": [
        "Prefer explicit package boundaries (`lib/` vs `test/`).",
        "Keep widget build methods small and focused.",
        "Watch for business logic leaking into UI widgets.",
    ],
    "auth": [
        "Ensure route guards and role checks are centralized.",
        "Avoid auth decisions duplicated across widgets/services.",
    ],
    "naming": "Use lower_snake_case for files and UpperCamelCase for types.",
}

MIGRATION_PATTERN_PAIRS: list[tuple[str, object, object]] = []
MIGRATION_MIXED_EXTENSIONS: set[str] = set()

_IMPORT_EXPORT_RE = re.compile(
    r"""(?m)^\s*(?:import|export|part)\s+['"]([^'"]+)['"]"""
)
_TYPE_RE = re.compile(
    r"(?m)^\s*(?:class|enum|mixin|extension|typedef)\s+([A-Za-z_]\w*)"
)
_FUNCTION_RE = re.compile(
    r"(?m)^\s*(?:[A-Za-z_]\w*(?:<[^>{}]+>)?\??\s+)?([A-Za-z_]\w*)\s*\([^)]*\)\s*(?:async\s*)?(?:\{|=>)"
)


module_patterns = make_module_patterns_extractor(
    _IMPORT_EXPORT_RE, module_name=__name__
)
api_surface = make_public_api_collector(
    _TYPE_RE, _FUNCTION_RE, module_name=__name__
)


__all__ = list(REVIEW_HOOK_EXPORTS)
