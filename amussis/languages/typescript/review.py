"""TypeScript-specific review heuristics and guidance."""

from __future__ import annotations

import re

from amussis.languages._framework.policy import (
    HOLISTIC_REVIEW_DIMENSIONS as _BASE_HOLISTIC_REVIEW_DIMENSIONS,
)
from amussis.languages._framework.review_api import sync_async_mix

HOLISTIC_REVIEW_DIMENSIONS: list[str] = [
    *_BASE_HOLISTIC_REVIEW_DIMENSIONS,
    "design_coherence",
    "initialization_coupling",
]

REVIEW_GUIDANCE = {
    "patterns": [
        "Check for `useEffect` with empty dependency arrays that should react to state changes",
        "Look for `setTimeout`/`setInterval` used for synchronization instead of proper async patterns",
        "Flag React components with >15 props — likely needs decomposition",
        "Check for `dangerouslySetInnerHTML` without sanitization",
        "Verify `useRef` isn't overused as a state escape hatch (>5 refs in a component)",
        "Look for Context providers nested >5 deep — consider composition or state management",
    ],
    "auth": [
        "Check `useAuth()` / `getServerSession()` / `requireAuth()` / `verifyToken()` consistency — sibling routes should use the same pattern",
        "Flag API routes that access request body without validation (zod, yup, or manual checks)",
        "Look for Supabase RLS bypass patterns — `service_role` key used outside server-only code",
        "Verify auth middleware on API routes — sibling handlers should all check auth or none",
        "Flag `createClient` with hardcoded keys or missing `cookies()` in server components",
    ],
    "naming": "TypeScript uses camelCase for functions/variables, PascalCase for types/components. "
    "Check for inconsistency within modules.",
}

MIGRATION_PATTERN_PAIRS = [
    (
        "class→functional components",
        re.compile(r"\bclass\s+\w+\s+extends\s+(?:React\.)?Component\b"),
        re.compile(r"\bfunction\s+\w+\s*\([^)]*\)\s*\{.*?return\s*\(?\s*<", re.DOTALL),
    ),
    ("axios→fetch", re.compile(r"\baxios\b"), re.compile(r"\bfetch\(")),
    ("moment→dayjs", re.compile(r"\bmoment\b"), re.compile(r"\bdayjs\b")),
    ("var→let/const", re.compile(r"\bvar\s+\w+"), re.compile(r"\b(?:let|const)\s+\w+")),
    ("require→import", re.compile(r"\brequire\("), re.compile(r"\bimport\s+")),
]

MIGRATION_MIXED_EXTENSIONS = {".js", ".ts", ".jsx", ".tsx"}


_TS_EXPORT_MARKERS = (
    (re.compile(r"\bexport\s+default\b"), "default_export"),
    (re.compile(r"\bexport\s+(?:function|const|class)\b"), "named_export"),
)
_SYNC_API_RE = re.compile(r"\bexport\s+function\s+\w+")
_ASYNC_API_RE = re.compile(r"\bexport\s+async\s+function\s+\w+")


def module_patterns(content: str) -> list[str]:
    """Return TypeScript-specific module convention markers for a file."""
    return [
        marker for pattern, marker in _TS_EXPORT_MARKERS if pattern.search(content)
    ]


def api_surface(file_contents: dict[str, str]) -> dict[str, list[str]]:
    """Compute TypeScript API-surface consistency context.

    ``file_contents`` keys are discovery keys -- already stated relative to
    the project root -- so they are anchored with :func:`rel_to_project`,
    never the CWD-anchored ``rel``: a prepare started from a project
    subdirectory must still emit the canonical ``src/api.ts`` spelling.
    """
    return sync_async_mix(file_contents, _SYNC_API_RE, _ASYNC_API_RE)


__all__ = [
    "REVIEW_GUIDANCE",
    "HOLISTIC_REVIEW_DIMENSIONS",
    "MIGRATION_PATTERN_PAIRS",
    "MIGRATION_MIXED_EXTENSIONS",
    "module_patterns",
    "api_surface",
]
