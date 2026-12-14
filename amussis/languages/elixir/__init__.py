"""Elixir language plugin — mix credo with Elixir-aware zone rules."""

from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule
from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

ELIXIR_ZONE_RULES = [
    ZoneRule(Zone.TEST, ["_test.exs", "/test/"]),
    ZoneRule(Zone.CONFIG, ["/config/"]),
    ZoneRule(Zone.GENERATED, ["/priv/static/"]),
    ZoneRule(Zone.VENDOR, ["/deps/"]),
] + COMMON_ZONE_RULES

generic_tool_lang(
    name="elixir",
    extensions=[".ex", ".exs"],
    tools=[
        {
            "label": "mix credo",
            "cmd": "mix credo --format=json",
            "fmt": "credo",
            "id": "credo_issue",
            "tier": 2,
            "capabilities": ["reads_project_config", "executes_project_build"],
        },
    ],
    exclude=["_build", "deps", "priv/static", "rel"],
    depth="shallow",
    detect_markers=["mix.exs"],
    zone_rules=ELIXIR_ZONE_RULES,
)
