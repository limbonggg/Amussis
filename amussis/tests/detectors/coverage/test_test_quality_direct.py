"""Behavioral tests for shared JavaScript/TypeScript placeholder detection."""

from __future__ import annotations

import pytest

from amussis.languages._framework.base.test_quality import is_placeholder_test


@pytest.mark.parametrize(
    ("content", "assertions", "test_functions"),
    [
        ("test('coverage smoke', () => { expect(1).toBe(1); });", 1, 1),
        ("test('placeholder', () => { expect('x').toEqual(\"x\"); });", 1, 1),
        ("test('placeholder', () => { expect(true).toBe(true); });", 1, 1),
        ("test('placeholder', () => { expect(1.0).toBe(1.00); });", 1, 1),
        (
            "test('a', () => { expect(1).toBe(1); });\n"
            "test('b', () => { expect(2).toBe(2); });",
            2,
            2,
        ),
    ],
)
def test_placeholder_test_detects_tautological_assertions(
    content: str, assertions: int, test_functions: int
) -> None:
    assert is_placeholder_test(
        content, assertions=assertions, test_functions=test_functions
    )


def test_placeholder_test_requires_tautology_ratio_or_label() -> None:
    content = (
        "test('real behavior', () => {\n"
        "  expect(compute()).toBe(42);\n"
        "  expect(compute()).toBe(42);\n"
        "});"
    )
    assert not is_placeholder_test(content, assertions=2, test_functions=1)


def test_placeholder_test_returns_false_without_assertions_or_tests() -> None:
    content = "test('placeholder', () => { expect(1).toBe(1); });"
    assert not is_placeholder_test(content, assertions=0, test_functions=1)
    assert not is_placeholder_test(content, assertions=1, test_functions=0)


def test_placeholder_test_detects_weak_to_be_defined_with_dynamic_imports() -> None:
    content = (
        "test('smoke', () => {\n"
        "  import('a'); import('b'); import('c');\n"
        "  expect(load()).toBeDefined();\n"
        "});"
    )
    assert is_placeholder_test(content, assertions=1, test_functions=1)
