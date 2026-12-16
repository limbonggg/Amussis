"""Bash/Shell language plugin — shellcheck."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="bash",
    extensions=[".sh", ".bash"],
    tools=[
        {
            "label": "shellcheck",
            "cmd": "shellcheck --format=json1 --source-path=SCRIPTDIR",
            "fmt": "shellcheck",
            "id": "shellcheck_warning",
            "tier": 2,
            "target_files": True,
            "accepted_exit_codes": [0, 1],
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="shallow",
)
