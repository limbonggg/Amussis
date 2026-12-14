"""Scala language plugin — scalac warnings."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="scala",
    extensions=[".scala"],
    tools=[
        {
            "label": "scalac",
            "cmd": "scalac -Xlint -d /tmp $(find . -name '*.scala') 2>&1",
            "fmt": "gnu",
            "id": "scalac_warning",
            "tier": 3,
            "capabilities": ["reads_project_config", "executes_project_build"],
        },
    ],
    exclude=["target", ".bsp"],
    depth="minimal",
    detect_markers=["build.sbt"],
)
