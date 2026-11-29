"""Julia language plugin — tree-sitter structural analysis."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="julia",
    extensions=[".jl"],
    tools=[
        {
            "label": "JuliaFormatter",
            "cmd": "julia -e 'using JuliaFormatter; format(\".\", verbose=true)'",
            "fmt": "gnu",
            "id": "julia_format",
            "tier": 3,
        },
    ],
    exclude=[".julia", "deps"],
    depth="minimal",
    detect_markers=["Project.toml", "JuliaProject.toml"],
    entry_patterns=["main.jl"],
)
