"""Haskell language plugin — hlint."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="haskell",
    extensions=[".hs"],
    tools=[
        {
            "label": "hlint",
            "cmd": "hlint --json --no-exit-code .",
            "fmt": "hlint",
            "id": "hlint_suggestion",
            "tier": 2,
            "capabilities": ["reads_project_config"],
        },
    ],
    exclude=[".stack-work", "dist-newstyle"],
    depth="minimal",
    detect_markers=["stack.yaml", "cabal.project"],
)
