"""F# language plugin — dotnet build."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="fsharp",
    extensions=[".fs", ".fsi", ".fsx"],
    tools=[
        {
            "label": "dotnet build",
            "cmd": "dotnet build --no-restore 2>&1",
            "fmt": "gnu",
            "id": "fsharp_error",
            "tier": 3,
            "capabilities": ["reads_project_config", "executes_project_build"],
        },
    ],
    depth="minimal",
    detect_markers=["*.fsproj"],
)
