"""Zig language plugin — zig build."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="zig",
    extensions=[".zig"],
    tools=[
        {
            "label": "zig build",
            "cmd": "zig build 2>&1",
            "fmt": "gnu",
            "id": "zig_error",
            "tier": 3,
        },
    ],
    depth="minimal",
    detect_markers=["build.zig"],
)
