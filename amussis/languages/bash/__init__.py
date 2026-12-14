"""Bash/Shell language plugin — shellcheck."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="bash",
    extensions=[".sh", ".bash"],
    tools=[
        {
            "label": "shellcheck",
            "cmd": "find . -name '*.sh' -o -name '*.bash' | xargs shellcheck -f gcc 2>/dev/null",
            "fmt": "gnu",
            "id": "shellcheck_warning",
            "tier": 2,
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="shallow",
)
