"""Scala language plugin — tree-sitter structural analysis.

Tool-less on purpose: ``scalac`` was invoked as a linter over a shell
file list, scanned excluded directories, and reported a clean run on a
no-op. Structural analysis is the honest coverage.
"""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="scala",
    extensions=[".scala"],
    tools=[],
    exclude=["target", ".bsp"],
    depth="minimal",
    detect_markers=["build.sbt"],
)
