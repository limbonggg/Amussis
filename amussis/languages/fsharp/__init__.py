"""F# language plugin — tree-sitter structural analysis.

Tool-less on purpose: ``dotnet build`` executes project build code and
reports a clean run on a no-op, so the tool phase could not tell a
verified build from an empty one.
"""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="fsharp",
    extensions=[".fs", ".fsi", ".fsx"],
    tools=[],
    depth="minimal",
    detect_markers=["*.fsproj"],
)
