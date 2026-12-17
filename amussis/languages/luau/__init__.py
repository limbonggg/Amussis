"""Luau language plugin — selene.

Luau is Roblox's typed dialect of Lua. It is registered separately from ``lua``
rather than as an extra extension on it because the two need different
tree-sitter grammars: the Lua grammar produces ERROR nodes for type
annotations, generics and ``export type`` declarations, which would silently
degrade every AST-backed detector on an ordinarily-typed Luau codebase.
"""

from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule
from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

LUAU_ZONE_RULES = [
    ZoneRule(
        Zone.TEST,
        ["/tests/", "/test/", ".spec.luau", ".test.luau", ".story.luau"],
    ),
    ZoneRule(
        Zone.CONFIG,
        ["/.luaurc", "/wally.toml", "/rokit.toml", "/aftman.toml", ".project.json"],
    ),
    ZoneRule(Zone.GENERATED, ["/sourcemap.json", "/_Index/"]),
    ZoneRule(Zone.VENDOR, ["/Packages/", "/ServerPackages/", "/DevPackages/"]),
] + COMMON_ZONE_RULES

LUAU_ENTRY_PATTERNS = [
    ".client.luau",
    ".server.luau",
    ".story.luau",
    ".spec.luau",
    "/init.luau",
    "/tests/",
    "/Controllers/",
    "/Services/",
]

generic_tool_lang(
    name="luau",
    extensions=[".luau"],
    tools=[
        {
            "label": "selene",
            "cmd": "selene --display-style quiet .",
            "fmt": "gnu",
            "id": "selene_warning",
            "tier": 2,
            "accepted_exit_codes": [0, 1],
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="minimal",
    detect_markers=[
        "*.project.json",
        "wally.toml",
        "rokit.toml",
        "aftman.toml",
        ".luaurc",
    ],
    default_src="src",
    entry_patterns=LUAU_ENTRY_PATTERNS,
    external_test_dirs=["tests", "test"],
    test_file_extensions=[".luau"],
    zone_rules=LUAU_ZONE_RULES,
)
