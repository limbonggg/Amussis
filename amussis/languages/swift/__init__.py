"""Swift language plugin — swiftlint."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="swift",
    extensions=[".swift"],
    tools=[
        {
            "label": "swiftlint",
            "cmd": "swiftlint lint --reporter json",
            "fmt": "json",
            "id": "swiftlint_violation",
            "tier": 2,
            "fix_cmd": "swiftlint --fix",
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="shallow",
    detect_markers=["Package.swift"],
)
