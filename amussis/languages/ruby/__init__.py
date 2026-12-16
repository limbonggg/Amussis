"""Ruby language plugin — rubocop.

Registers a generic amussis language plugin for Ruby projects.  RuboCop is
the sole external tool requirement; tree-sitter provides function/class
extraction for duplicate detection and import-graph analysis at no extra cost.
"""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="ruby",
    extensions=[".rb"],
    tools=[
        {
            "label": "rubocop",
            "cmd": "rubocop --format=json",
            "fmt": "rubocop",
            "id": "rubocop_offense",
            "tier": 2,
            "accepted_exit_codes": [0, 1],
            "fix_cmd": "rubocop --auto-correct",
            "fix_target_files": True,
            "capabilities": ["reads_project_config"],
        },
    ],
    exclude=[
        "vendor",
        ".bundle",
        "coverage",
        "tmp",
        "log",
        "bin",
    ],
    depth="shallow",
    default_src=".",
    external_test_dirs=["spec", "test"],
    detect_markers=[
        "Gemfile",
        "Rakefile",
        ".ruby-version",
        "*.gemspec",
    ],
)
