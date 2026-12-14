"""Julia language plugin — tree-sitter structural analysis.

Tool-less on purpose: the only candidate tool, JuliaFormatter, rewrites
user source in place (``format(".")`` defaults to overwriting), which a
read-only scan must never do outside autofix/rollback. Registering no
tools keeps the scan honest — capability reporting lists linting as
missing instead of running a mutating command.
"""

from __future__ import annotations

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="julia",
    extensions=[".jl"],
    tools=[],
    exclude=[".julia", "deps"],
    depth="minimal",
    detect_markers=["Project.toml", "JuliaProject.toml"],
    entry_patterns=["main.jl"],
)
