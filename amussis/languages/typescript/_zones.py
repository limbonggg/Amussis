"""Zone/path classification rules for TypeScript."""

from __future__ import annotations

from amussis.languages._framework.base.js_ts_zones import js_ts_zone_rules

TS_ZONE_RULES = js_ts_zone_rules(
    generated=(".d.ts", "/migrations/"),
    extra_config=("tsconfig",),
)

__all__ = ["TS_ZONE_RULES"]
