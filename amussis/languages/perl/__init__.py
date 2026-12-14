"""Perl language plugin — perlcritic."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="perl",
    extensions=[".pl", ".pm"],
    tools=[
        {
            "label": "perlcritic",
            "cmd": "perlcritic --quiet --severity=1 . 2>&1",
            "fmt": "gnu",
            "id": "perlcritic_violation",
            "tier": 2,
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="minimal",
)
