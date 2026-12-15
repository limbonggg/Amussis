"""Nim language plugin — tree-sitter structural analysis.

Tool-less on purpose: ``nim check`` silently capped its file list at
twenty entries, so a clean result never covered the whole project.
"""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="nim",
    extensions=[".nim"],
    tools=[],
    depth="minimal",
    detect_markers=["*.nimble"],
)
