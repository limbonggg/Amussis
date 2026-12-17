"""Regression contract for C# namespace imports in unused-import analysis.

A C# ``using System;`` imports a namespace, not a single symbol, so lexical
frequency cannot decide whether ``Console`` or an extension method is unused.
The spec must not advertise or register the Unused imports phase; the resolver
stays available for direct resolver tests and dependency analysis.
"""

from __future__ import annotations

from amussis.languages._framework.generic_support.capabilities import (
    AST_SMELLS_LABEL,
    COHESION_LABEL,
    UNUSED_IMPORTS_LABEL,
    treesitter_phase_labels_for_spec,
)
from amussis.languages._framework.treesitter.analysis.unused_imports import (
    detect_unused_imports,
)
from amussis.languages._framework.treesitter.specs.compiled import CSHARP_SPEC


def test_csharp_spec_omits_namespace_import_query():
    assert CSHARP_SPEC.import_query == ""
    assert CSHARP_SPEC.resolve_import is None


def test_csharp_namespace_using_is_not_reported_as_unused(tmp_path):
    source = tmp_path / "Program.cs"
    source.write_text(
        "using System;\n\nclass Program {\n    static void Main() {\n"
        '        Console.WriteLine("ok");\n    }\n}\n',
        encoding="utf-8",
    )

    assert detect_unused_imports([str(source)], CSHARP_SPEC) == ([], 0)


def test_csharp_capability_labels_do_not_advertise_unused_imports():
    labels = treesitter_phase_labels_for_spec(CSHARP_SPEC)

    assert labels == (AST_SMELLS_LABEL, COHESION_LABEL)
    assert UNUSED_IMPORTS_LABEL not in labels


def test_csharp_config_does_not_register_unused_imports_phase():
    from amussis.languages.csharp import CSharpConfig

    labels = [phase.label for phase in CSharpConfig().phases]

    assert UNUSED_IMPORTS_LABEL not in labels
