"""Lua language plugin — luacheck."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="lua",
    extensions=[".lua"],
    tools=[
        {
            "label": "luacheck",
            "cmd": "luacheck . --formatter=plain 2>&1",
            "fmt": "gnu",
            "id": "luacheck_warning",
            "tier": 2,
            "accepted_exit_codes": [0, 1, 2],
            "capabilities": ["reads_project_config", "executes_project_tool"],
        },
    ],
    depth="minimal",
)
