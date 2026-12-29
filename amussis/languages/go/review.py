"""Review guidance hooks for Go.

Originally contributed by tinker495 (KyuSeok Jung) in PR #128.
"""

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
        "Prefer explicit package boundaries with clear API surfaces.",
        "Keep exported functions focused and well-documented.",
        "Watch for error-handling inconsistencies (sentinel vs wrapped errors).",
    ],
    "auth": [
        "Ensure middleware-based auth guards are centralized.",
        "Avoid duplicating auth checks across handlers.",
    ],
    "naming": "Use camelCase for unexported and PascalCase for exported identifiers.",
}

MIGRATION_PATTERN_PAIRS: list[tuple[str, object, object]] = []
MIGRATION_MIXED_EXTENSIONS: set[str] = set()

_IMPORT_RE = re.compile(r"""(?m)^\s*(?:import\s+)?"([^"]+)"\s*$""")
_TYPE_RE = re.compile(r"(?m)^\s*type\s+([A-Z]\w*)\s+(?:struct|interface)\b")
_FUNCTION_RE = re.compile(
    r"(?m)^func\s+(?:\(\s*\w+\s+\*?\w+\s*\)\s*)?([A-Z]\w*)\s*\("
)


module_patterns = make_module_patterns_extractor(_IMPORT_RE, module_name=__name__)
api_surface = make_public_api_collector(
    _TYPE_RE, _FUNCTION_RE, module_name=__name__
)


__all__ = list(REVIEW_HOOK_EXPORTS)
