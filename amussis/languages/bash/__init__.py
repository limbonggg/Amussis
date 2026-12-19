"""Bash/Shell language plugin — shellcheck."""

import shlex

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang
from amussis.languages._framework.generic_parts.tool_runner import (
    python_module_launcher,
)

generic_tool_lang(
    name="bash",
    extensions=[".sh", ".bash"],
    tools=[
        {
            "label": "shellcheck",
            "cmd": shlex.join(
                python_module_launcher("amussis.languages.bash.shellcheck_tool")
            ),
            "fmt": "gnu",
            "id": "shellcheck_warning",
            "tier": 2,
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="shallow",
)
