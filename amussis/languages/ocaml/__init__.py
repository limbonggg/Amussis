"""OCaml language plugin — compiler warnings."""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="ocaml",
    extensions=[".ml", ".mli"],
    tools=[
        {
            "label": "ocaml check",
            "cmd": "ocamlfind ocamlopt -c $(find . -name '*.ml' -maxdepth 3 | head -20) 2>&1",
            "fmt": "gnu",
            "id": "ocaml_error",
            "tier": 3,
            "capabilities": ["reads_project_config", "executes_project_build"],
        },
    ],
    depth="minimal",
    detect_markers=["dune-project", "opam"],
)
