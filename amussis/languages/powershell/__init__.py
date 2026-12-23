"""PowerShell language plugin — PSScriptAnalyzer."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="powershell",
    extensions=[".ps1", ".psm1"],
    tools=[
        {
            "label": "PSScriptAnalyzer",
            # No `$` in the script and the pipeline stays inside the double
            # quotes, so the command tokenizes to direct argv on every
            # platform instead of `/bin/sh -c`, which expands `$_`.
            "cmd": (
                "pwsh -NoProfile -Command \"Invoke-ScriptAnalyzer -Path ."
                " -Recurse | ConvertTo-Json -Depth 4 -AsArray\""
            ),
            "fmt": "psscriptanalyzer",
            "id": "psscriptanalyzer_warning",
            "tier": 2,
            "capabilities": ["reads_project_config", "executes_project_tool"],
        },
    ],
    depth="minimal",
)
