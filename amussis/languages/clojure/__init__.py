"""Clojure language plugin — clj-kondo."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="clojure",
    extensions=[".clj", ".cljs", ".cljc"],
    tools=[
        {
            "label": "clj-kondo",
            "cmd": (
                "clj-kondo --lint . --config "
                "'{:output {:format :json :canonical-paths true :summary false}}' "
                "--cache false"
            ),
            "fmt": "clj_kondo",
            "id": "clj_kondo_issue",
            "tier": 2,
            "accepted_exit_codes": [0, 2, 3],
            "capabilities": ["reads_project_config"],
        },
    ],
    depth="minimal",
    detect_markers=["deps.edn", "project.clj"],
)
