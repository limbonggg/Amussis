"""OCaml language plugin — tree-sitter structural analysis.

Tool-less on purpose: ``ocamlfind ocamlopt -c`` capped its file list at
twenty entries and wrote compiler artifacts into the scanned tree.
"""

from amussis.languages._framework.generic_parts.plugin import generic_tool_lang

generic_tool_lang(
    name="ocaml",
    extensions=[".ml", ".mli"],
    tools=[],
    depth="minimal",
    detect_markers=["dune-project", "opam"],
)
