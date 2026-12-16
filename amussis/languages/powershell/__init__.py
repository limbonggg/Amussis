"""PowerShell language plugin — PSScriptAnalyzer."""

from __future__ import annotations

import base64

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

_PSSA_SCRIPT = """
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$records = @(
    Invoke-ScriptAnalyzer -Path . -Recurse | ForEach-Object {
        [pscustomobject]@{
            ScriptPath = [string]$_.ScriptPath
            StartLine = [int]$_.Extent.StartLineNumber
            StartColumn = [int]$_.Extent.StartColumnNumber
            EndLine = [int]$_.Extent.EndLineNumber
            EndColumn = [int]$_.Extent.EndColumnNumber
            RuleName = [string]$_.RuleName
            Message = [string]$_.Message
            Severity = [string]$_.Severity
        }
    }
)
if ($records.Count -eq 0) {
    '[]'
} else {
    $records | ConvertTo-Json -Depth 5 -AsArray -EnumsAsStrings
}
""".strip()

# EncodedCommand keeps the fixed script free of shell metacharacters so the
# shared runner spawns pwsh as direct argv on POSIX and Windows alike.
_PSSA_COMMAND = (
    "pwsh -NoLogo -NoProfile -NonInteractive -EncodedCommand "
    + base64.b64encode(_PSSA_SCRIPT.encode("utf-16-le")).decode("ascii")
)

generic_tool_lang(
    name="powershell",
    extensions=[".ps1", ".psm1"],
    tools=[
        {
            "label": "PSScriptAnalyzer",
            "cmd": _PSSA_COMMAND,
            "fmt": "psscriptanalyzer",
            "id": "psscriptanalyzer_warning",
            "tier": 2,
            "capabilities": ["reads_project_config", "executes_project_tool"],
        },
    ],
    depth="minimal",
)
