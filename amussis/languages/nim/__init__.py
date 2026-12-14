"""Nim language plugin — nim check."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="nim",
    extensions=[".nim"],
    tools=[
        {
            "label": "nim check",
            "cmd": "nim check $(find . -name '*.nim' -maxdepth 2 | head -20) 2>&1",
            "fmt": "gnu",
            "id": "nim_error",
            "tier": 3,
            "capabilities": ["reads_project_config", "executes_project_build"],
        },
    ],
    depth="minimal",
    detect_markers=["*.nimble"],
)
