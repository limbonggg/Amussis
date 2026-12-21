"""Perl language plugin — perlcritic."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="perl",
    extensions=[".pl", ".pm"],
    tools=[
        {
            "label": "perlcritic",
            # The default format (`%m at line %l, column %c.`) has no file
            # prefix, so the gnu parser cannot attribute a violation.
            "cmd": (
                "perlcritic --quiet --severity=1"
                " --verbose '%f:%l:%c: %m\\n' ."
            ),
            "fmt": "gnu",
            "id": "perlcritic_violation",
            "tier": 2,
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="minimal",
)
