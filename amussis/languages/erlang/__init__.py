"""Erlang language plugin — dialyzer."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="erlang",
    extensions=[".erl", ".hrl"],
    tools=[
        {
            "label": "dialyzer",
            "cmd": "dialyzer --src -r . 2>&1",
            "fmt": "gnu",
            "id": "dialyzer_warning",
            "tier": 2,
            "accepted_exit_codes": [0, 2],
            "capabilities": ["reads_project_config", "executes_project_build"],
        },
    ],
    depth="shallow",
    detect_markers=["rebar.config", "rebar.lock"],
)
