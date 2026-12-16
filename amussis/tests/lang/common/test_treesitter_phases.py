"""Contracts for file-specific Tree-sitter specifications in shared phases."""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from amussis.languages._framework.treesitter import (
    CPP_SPEC,
    JS_SPEC,
    TreeSitterLangSpec,
)
from amussis.languages._framework.treesitter.analysis import (
    cohesion,
    smells,
    unused_imports,
)
from amussis.languages._framework.treesitter.analysis.unused_imports import (
    detect_unused_imports,
)
from amussis.languages._framework.treesitter.phases import (
    make_ast_smells_phase,
    make_cohesion_phase,
    make_unused_imports_phase,
)
from amussis.languages._framework.treesitter.specs.compiled import DART_SPEC

pytestmark = pytest.mark.usefixtures("set_project_root")


@dataclass
class _Resolver:
    """A valid callable resolver need not be hashable."""

    def __call__(self, spec: str, source: str, root: str) -> str | None:
        return None


@pytest.mark.parametrize("factory", [make_ast_smells_phase, make_cohesion_phase])
@pytest.mark.parametrize("dispatch", [False, True])
def test_specs_do_not_require_hashable_resolvers(
    tmp_path, monkeypatch, factory, dispatch
):
    files = ["native.c", "widget.cpp", "shared.h"]
    spec = replace(CPP_SPEC, resolve_import=_Resolver())
    calls = []

    def detect(file_list, file_spec):
        calls.append((file_list, file_spec))
        return [], len(file_list)

    def detect_single_pass(file_list, file_spec):
        calls.append((file_list, file_spec))
        return [], [], len(file_list)

    monkeypatch.setattr(smells, "detect_smells_single_pass", detect_single_pass)
    monkeypatch.setattr(cohesion, "detect_responsibility_cohesion", detect)
    phase = factory(spec, spec_for_file=(lambda _: spec) if dispatch else None)

    expected = (
        {"smells": len(files)}
        if factory is make_ast_smells_phase
        else {"responsibility_cohesion": len(files)}
    )
    assert phase.run(
        tmp_path, SimpleNamespace(file_finder=lambda _: files, zone_map=None)
    ) == ([], expected)
    assert calls == [(files, spec)]


@pytest.mark.parametrize("factory", [make_ast_smells_phase, make_cohesion_phase])
def test_empty_file_list_does_not_initialize_parsers(tmp_path, monkeypatch, factory):
    def unavailable(_grammar):
        raise AssertionError("Empty scans must not initialize a parser")

    for module in ("smells", "cohesion"):
        monkeypatch.setattr(
            f"amussis.languages._framework.treesitter.analysis.{module}._get_parser",
            unavailable,
        )

    assert factory(CPP_SPEC).run(
        tmp_path, SimpleNamespace(file_finder=lambda _: [], zone_map=None)
    ) == ([], {})


@pytest.mark.parametrize(
    "factory, detector",
    [
        (make_ast_smells_phase, "smells"),
        (make_cohesion_phase, "responsibility_cohesion"),
        (make_unused_imports_phase, "unused"),
    ],
)
def test_population_comes_from_the_analyzer_not_the_file_list(
    tmp_path, monkeypatch, factory, detector
):
    """An analyzer that parsed nothing must publish no denominator at all.

    Every tree-sitter analyzer returns ``(entries, checked)`` and the phase
    takes its population from ``checked``. With a non-empty file list and an
    analyzer reporting zero, a published denominator can only have come from
    ``len(file_list)`` — the fabrication that gave a declining language a clean
    100 % denominator for files it never looked at.
    """
    monkeypatch.setattr(smells, "detect_smells_single_pass", lambda *_a, **_k: ([], [], 0))
    monkeypatch.setattr(cohesion, "detect_responsibility_cohesion", lambda *_a, **_k: ([], 0))
    monkeypatch.setattr(unused_imports, "detect_unused_imports", lambda *_a, **_k: ([], 0))

    files = [str(tmp_path / f"f{i}.py") for i in range(3)]
    lang = SimpleNamespace(
        file_finder=lambda _p: files,
        zone_map=None,
        detector_coverage={},
        coverage_warnings=[],
    )

    issues, potentials = factory(CPP_SPEC).run(tmp_path, lang)

    assert issues == []
    assert potentials == {}, f"{detector} charged {potentials} for 3 unparsed files"


def test_dart_decline_publishes_reduced_coverage_without_denominator(tmp_path):
    """Dart is the live case: the analyzer declines explicitly, never silently.

    ``DART_SPEC.import_query`` is non-empty, which is why ``all_treesitter_phases``
    registers the Unused imports phase for every Dart project; the analyzer then
    returns early because Dart import usage needs library resolution the tree-sitter
    path cannot do. The phase publishes a reduced-coverage record and no denominator,
    so a clean scan cannot read as evidence of used imports. No grammar is
    initialised on this path, so the pin holds with or without the language pack.
    """
    files = []
    for i in range(3):
        module = tmp_path / f"m{i}.dart"
        module.write_text("import 'dart:math' as math;\nconst answer = 42;\n")
        files.append(str(module))

    assert DART_SPEC.import_query, "the premise: a Dart project registers the phase"

    synthetic = TreeSitterLangSpec(
        grammar="dart",
        function_query="(function_signature name: (identifier) @name) @func",
        comment_node_types=frozenset({"comment"}),
        import_query="(uri (string_literal) @path) @import",
    )

    for spec in (DART_SPEC, synthetic):
        assert detect_unused_imports(files, spec) == ([], 0)

        lang = SimpleNamespace(
            file_finder=lambda _p: list(files),
            zone_map=None,
            detector_coverage={},
            coverage_warnings=[],
        )
        issues, potentials = make_unused_imports_phase(spec).run(tmp_path, lang)

        assert issues == []
        assert potentials == {}, "a declined analyzer published a clean denominator"
        coverage = lang.detector_coverage["unused"]
        assert coverage["status"] == "reduced"
        assert coverage["reason"] == "semantic_analysis_required"
        assert coverage["confidence"] == 0.0
        assert "dart" in coverage["summary"]
        assert [entry["detector"] for entry in lang.coverage_warnings] == ["unused"]


def test_dart_decline_with_no_files_publishes_no_coverage_warning(tmp_path):
    lang = SimpleNamespace(
        file_finder=lambda _p: [],
        zone_map=None,
        detector_coverage={},
        coverage_warnings=[],
    )

    issues, potentials = make_unused_imports_phase(DART_SPEC).run(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


class _EmptyTreeRoot:
    """A parsed tree with no statements: every smell rule walks it, finds nothing."""

    type = "program"
    children = ()
    child_count = 0


def test_unreadable_file_charges_no_smells_check(tmp_path, monkeypatch):
    """A file the parse cache cannot read shrinks the denominator.

    ``get_or_parse_tree`` returns ``None`` for an unreadable path, so both smell
    rules are silent for it. Silence was already reported as a coverage gap;
    charging the same file as a *passed* check on top of that is the second half
    of the fabrication. The parser is stubbed so the pin needs no grammar: only
    the cache's read path is real.
    """
    readable = tmp_path / "clean.js"
    readable.write_text("function f() { return 1; }\n")
    unreadable = tmp_path / "missing.js"

    tree = SimpleNamespace(root_node=_EmptyTreeRoot())
    monkeypatch.setattr(
        smells,
        "_get_parser",
        lambda _grammar: (SimpleNamespace(parse=lambda _bytes: tree), object()),
    )

    lang = SimpleNamespace(
        file_finder=lambda _p: [str(readable), str(unreadable)],
        zone_map=None,
        detector_coverage={},
        coverage_warnings=[],
    )
    issues, potentials = make_ast_smells_phase(JS_SPEC).run(tmp_path, lang)

    assert issues == []
    assert potentials == {"smells": 1}, (
        f"two files listed, one parsed: {potentials}"
    )
    assert lang.detector_coverage["treesitter_parse"]["reason"] == "unreadable_file"
    assert potentials["smells"] <= 1
