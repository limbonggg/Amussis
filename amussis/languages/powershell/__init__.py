"""PowerShell language plugin — PSScriptAnalyzer."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="powershell",
    extensions=[".ps1", ".psm1"],
    tools=[
        {
            "label": "PSScriptAnalyzer",
            "cmd": (
                "pwsh -Command \"Invoke-ScriptAnalyzer -Path . -Recurse"
                " | ForEach-Object { '{0}:{1}: {2}' -f $_.ScriptName,$_.Line,$_.Message }\""
            ),
            "fmt": "gnu",
            "id": "psscriptanalyzer_warning",
            "tier": 2,
            "capabilities": ["reads_project_config", "executes_project_tool"],
        },
    ],
    depth="minimal",
)
