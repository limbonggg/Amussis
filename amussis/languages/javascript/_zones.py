"""Zone/path classification rules for JavaScript.

Zone rules from @claytona500 PR #478.
"""

from __future__ import annotations

from amussis.languages._framework.base.js_ts_zones import js_ts_zone_rules

JS_ZONE_RULES = js_ts_zone_rules(extra_config=("babel.config",))

__all__ = ["JS_ZONE_RULES"]
