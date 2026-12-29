"""Shared test-quality heuristics for Jest/Vitest-style test suites.

Used by the JavaScript and TypeScript test-coverage modules; the classifier
was an exact clone in both, so one copy keeps their placeholder detection in
lockstep.
"""

from __future__ import annotations

import re

PLACEHOLDER_LABEL_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bcoverage smoke\b",
        r"\bdirect test coverage entry\b",
        r"\bplaceholder\b",
    ]
]

EXPECT_COMPARISON_RE = re.compile(
    r"""expect\(\s*(?P<left>[^)]+?)\s*\)\s*\.(?:toBe|toEqual|toStrictEqual)\(\s*(?P<right>[^)]+?)\s*\)"""
)

EXPECT_TO_BE_DEFINED_RE = re.compile(r"""\.toBeDefined\s*\(""")


def _normalize_tautology_token(token: str) -> str | None:
    value = token.strip().rstrip(";")
    if not value:
        return None
    if value in {"true", "false", "null", "undefined"}:
        return value
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
        return str(float(value)) if "." in value else str(int(value))
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'", "`"}:
        return f"str:{value[1:-1]}"
    return None


def _count_test_patterns(content: str) -> tuple[int, int]:
    tautological = 0
    weak_to_be_defined = 0
    for line in content.splitlines():
        match = EXPECT_COMPARISON_RE.search(line)
        if not match:
            if EXPECT_TO_BE_DEFINED_RE.search(line):
                weak_to_be_defined += 1
            continue
        left = _normalize_tautology_token(match.group("left"))
        right = _normalize_tautology_token(match.group("right"))
        if left is not None and left == right:
            tautological += 1
    return tautological, weak_to_be_defined


def _has_placeholder_label(content: str) -> bool:
    return any(pattern.search(content) for pattern in PLACEHOLDER_LABEL_PATTERNS)


def _is_tautological_placeholder(
    tautological: int,
    assertions: int,
    test_functions: int,
    has_placeholder_label: bool,
) -> bool:
    if tautological <= 0:
        return False
    if tautological >= assertions and (
        has_placeholder_label or assertions <= test_functions
    ):
        return True
    return has_placeholder_label and (tautological / max(assertions, 1)) >= 0.5


def _is_weak_placeholder(
    content: str,
    weak_to_be_defined: int,
    assertions: int,
    has_placeholder_label: bool,
) -> bool:
    if weak_to_be_defined < assertions:
        return False
    if has_placeholder_label:
        return True
    return len(re.findall(r"\bimport\s*\(", content)) >= 3


def is_placeholder_test(content: str, *, assertions: int, test_functions: int) -> bool:
    """Heuristic for synthetic coverage-smoke tests with tautological assertions."""
    if assertions <= 0 or test_functions <= 0:
        return False

    tautological, weak_to_be_defined = _count_test_patterns(content)
    if tautological == 0 and weak_to_be_defined == 0:
        return False

    has_placeholder_label = _has_placeholder_label(content)
    if _is_tautological_placeholder(
        tautological, assertions, test_functions, has_placeholder_label
    ):
        return True
    return _is_weak_placeholder(
        content, weak_to_be_defined, assertions, has_placeholder_label
    )


__all__ = ["is_placeholder_test"]
