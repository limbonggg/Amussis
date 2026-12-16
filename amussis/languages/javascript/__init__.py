"""JavaScript/JSX language plugin — ESLint."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang
from amussis.languages.javascript import test_coverage as js_test_coverage
from amussis.languages.javascript._zones import JS_ZONE_RULES

generic_tool_lang(
    name="javascript",
    extensions=[".js", ".jsx", ".mjs", ".cjs"],
    tools=[
        {
            "label": "ESLint",
            "cmd": "npx --no-install eslint . --format json --no-error-on-unmatched-pattern",
            "fmt": "eslint",
            "id": "eslint_warning",
            "tier": 2,
            "accepted_exit_codes": [0, 1],
            "fix_cmd": "npx --no-install eslint --fix --no-error-on-unmatched-pattern",
            "fix_target_files": True,
            "capabilities": ["reads_project_config", "executes_project_tool"],
        },
    ],
    exclude=["node_modules", "dist", "build", ".next", "coverage"],
    depth="shallow",
    detect_markers=["package.json"],
    default_src="src",
    zone_rules=JS_ZONE_RULES,
    frameworks=True,
    test_coverage_module=js_test_coverage,
    test_file_extensions=[".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"],
)
