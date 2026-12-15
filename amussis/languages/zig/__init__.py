"""Zig language plugin — tree-sitter structural analysis.

Tool-less on purpose: ``zig build`` on a library is a no-op that exits
zero with no output, which the tool phase read as a clean scan.
"""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="zig",
    extensions=[".zig"],
    tools=[],
    depth="minimal",
    detect_markers=["build.zig"],
)
