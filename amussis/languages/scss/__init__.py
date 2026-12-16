"""SCSS language plugin -- stylelint.

The explicit ``treesitter_spec=None`` is an opt-out: the declaration skeleton
would otherwise resolve a spec by plugin name from the framework registry.
No spec is registered under "scss" today; if one ever is, this plugin stays
tool-only rather than silently acquiring AST analysis it never declared.
"""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="scss",
    extensions=[".scss", ".sass"],
    tools=[
        {
            "label": "stylelint",
            "cmd": "stylelint '**/*.scss' '**/*.sass' --formatter unix --max-warnings 1000",
            "fmt": "gnu",
            "id": "stylelint_issue",
            "tier": 2,
            "accepted_exit_codes": [0, 2],
            "fix_cmd": "stylelint --fix",
            "fix_target_files": True,
            "capabilities": ["reads_project_config", "executes_project_tool"],
        },
    ],
    exclude=["node_modules", "_output", ".quarto", "vendor"],
    detect_markers=["_scss", ".stylelintrc"],
    treesitter_spec=None,
)
