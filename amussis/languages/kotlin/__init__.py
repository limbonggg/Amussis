"""Kotlin language plugin — ktlint, package-aware import graph."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang
from amussis.languages.kotlin._zones import KOTLIN_ZONE_RULES
from amussis.languages.kotlin.deps import build_kotlin_dep_graph
from amussis.languages.kotlin.fixers import make_ktlint_fixer

_config = generic_tool_lang(
    name="kotlin",
    extensions=[".kt", ".kts"],
    tools=[
        {
            "label": "ktlint",
            "cmd": "ktlint --reporter=json",
            "fmt": "ktlint",
            "id": "ktlint_violation",
            "tier": 2,
            "fix_cmd": "ktlint --format --log-level=none",
        },
    ],
    exclude=["build"],
    depth="shallow",
    detect_markers=["build.gradle.kts", "build.gradle"],
    dep_graph_builder=build_kotlin_dep_graph,
    # Gradle build scripts are run by Gradle, never imported.
    entry_patterns=[".gradle.kts"],
    zone_rules=KOTLIN_ZONE_RULES,
)

_config.fixers["ktlint-violation"] = make_ktlint_fixer(_config.file_finder)
_config.detect_commands["ktlint_violation"] = _config.fixers["ktlint-violation"].detect
