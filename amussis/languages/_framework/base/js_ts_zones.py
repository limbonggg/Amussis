"""Shared zone rules for the JavaScript and TypeScript language plugins.

Their test and tooling path conventions were an exact clone; one definition
keeps the classification in lockstep, the same way ``test_quality`` shares
placeholder detection between the two plugins.
"""

from __future__ import annotations

from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule

_JS_TS_TEST_PATTERNS = (
    "/__tests__/",
    ".test.",
    ".spec.",
    ".stories.",
    "/__mocks__/",
    "setupTests.",
)
_JS_TS_CONFIG_PATTERNS = (
    "vite.config",
    "tailwind.config",
    "postcss.config",
    "eslint",
    "prettier",
    "jest.config",
    "vitest.config",
    "next.config",
    "webpack.config",
)


def js_ts_zone_rules(
    *,
    generated: tuple[str, ...] = (),
    extra_config: tuple[str, ...] = (),
) -> list[ZoneRule]:
    """Build zone rules shared by the JavaScript and TypeScript plugins."""
    rules: list[ZoneRule] = []
    if generated:
        rules.append(ZoneRule(Zone.GENERATED, list(generated)))
    rules.append(ZoneRule(Zone.TEST, list(_JS_TS_TEST_PATTERNS)))
    rules.append(
        ZoneRule(Zone.CONFIG, [*_JS_TS_CONFIG_PATTERNS, *extra_config])
    )
    return rules + COMMON_ZONE_RULES


__all__ = ["js_ts_zone_rules"]
