"""Tests for framework phase builder helpers and treesitter phase factories."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from amussis.languages._framework.base.phase_builders import (
    SHARED_PHASE_FACTORIES,
    detector_phase_boilerplate_duplication,
    detector_phase_duplicates,
    detector_phase_security,
    detector_phase_signature,
    detector_phase_subjective_review,
    detector_phase_test_coverage,
    shared_subjective_duplicates_tail,
)
from amussis.languages._framework.base.shared_phases import (
    phase_boilerplate_duplication,
    phase_dupes,
    phase_security,
    phase_signature,
    phase_subjective_review,
    phase_test_coverage,
)
from amussis.languages._framework.base.types import DetectorPhase

# ── Individual factory functions ──────────────────────────────


def test_detector_phase_test_coverage_returns_correct_label():
    phase = detector_phase_test_coverage()
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Test coverage"
    assert phase.slow is False


def test_detector_phase_security_returns_correct_label():
    phase = detector_phase_security()
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Security"
    assert phase.slow is False


def test_detector_phase_signature_returns_correct_label():
    phase = detector_phase_signature()
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Signature analysis"
    assert phase.slow is False


def test_detector_phase_subjective_review_returns_correct_label():
    phase = detector_phase_subjective_review()
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Subjective review"
    assert phase.slow is False


def test_detector_phase_duplicates_is_slow():
    phase = detector_phase_duplicates()
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Duplicates"
    assert phase.slow is True


def test_detector_phase_boilerplate_duplication_is_slow():
    phase = detector_phase_boilerplate_duplication()
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Boilerplate duplication"
    assert phase.slow is True


# ── All factory functions produce callable run ────────────────


def test_each_factory_wires_its_own_shared_phase_function():
    """Each factory must run *its* shared phase, not just any callable.

    The bug class this catches: a factory copy-pasted from a neighbour keeps the
    label but runs the wrong detector, so the scan reports the wrong findings
    under the right heading. `phase_security` is pre-bound with the default
    security detector via `functools.partial`, so identity is asserted against
    the partial's `.func`.
    """
    expected = {
        "test_coverage": phase_test_coverage,
        "security": phase_security,
        "signature": phase_signature,
        "subjective_review": phase_subjective_review,
        "duplicates": phase_dupes,
        "boilerplate_duplication": phase_boilerplate_duplication,
    }

    for name, factory in SHARED_PHASE_FACTORIES.items():
        phase = factory()
        run_fn = getattr(phase.run, "func", phase.run)
        assert run_fn is expected[name], f"{name} runs {run_fn!r}"


# ── shared_subjective_duplicates_tail ─────────────────────────


def test_shared_tail_default_has_three_phases():
    """Default tail: subjective review, boilerplate duplication, duplicates."""
    phases = shared_subjective_duplicates_tail()
    assert len(phases) == 3
    assert phases[0].label == "Subjective review"
    assert phases[1].label == "Boilerplate duplication"
    assert phases[2].label == "Duplicates"


def test_shared_tail_with_pre_duplicates_inserts_in_middle():
    """Extra phases go between subjective review and boilerplate duplication."""
    custom = DetectorPhase("Custom detector", lambda p, lang: ([], {}))
    phases = shared_subjective_duplicates_tail(pre_duplicates=[custom])
    assert len(phases) == 4
    assert phases[0].label == "Subjective review"
    assert phases[1].label == "Custom detector"
    assert phases[2].label == "Boilerplate duplication"
    assert phases[3].label == "Duplicates"


def test_shared_tail_with_multiple_pre_duplicates():
    """Multiple pre_duplicates are inserted in order."""
    custom_a = DetectorPhase("Alpha", lambda p, lang: ([], {}))
    custom_b = DetectorPhase("Beta", lambda p, lang: ([], {}))
    phases = shared_subjective_duplicates_tail(pre_duplicates=[custom_a, custom_b])
    assert len(phases) == 5
    labels = [p.label for p in phases]
    assert labels == [
        "Subjective review",
        "Alpha",
        "Beta",
        "Boilerplate duplication",
        "Duplicates",
    ]


def test_shared_tail_empty_pre_duplicates_same_as_default():
    """Empty list for pre_duplicates behaves like None."""
    phases = shared_subjective_duplicates_tail(pre_duplicates=[])
    assert len(phases) == 3


def test_shared_tail_slow_flags():
    """Last two phases (boilerplate duplication + duplicates) are slow."""
    phases = shared_subjective_duplicates_tail()
    assert phases[0].slow is False  # subjective review
    assert phases[1].slow is True   # boilerplate duplication
    assert phases[2].slow is True   # duplicates


# ── Treesitter phase factories ────────────────────────────────


def test_make_ast_smells_phase_label():
    from amussis.languages._framework.treesitter.phases import make_ast_smells_phase

    spec = MagicMock()
    phase = make_ast_smells_phase(spec)
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "AST smells"
    assert phase.slow is False


def test_make_cohesion_phase_label():
    from amussis.languages._framework.treesitter.phases import make_cohesion_phase

    spec = MagicMock()
    phase = make_cohesion_phase(spec)
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Responsibility cohesion"


def test_make_unused_imports_phase_label():
    from amussis.languages._framework.treesitter.phases import (
        make_unused_imports_phase,
    )

    spec = MagicMock()
    phase = make_unused_imports_phase(spec)
    assert isinstance(phase, DetectorPhase)
    assert phase.label == "Unused imports"


def test_make_ast_smells_phase_run_with_no_issues():
    """Run an AST smells phase when detectors return empty results."""
    from amussis.languages._framework.treesitter.phases import make_ast_smells_phase

    spec = MagicMock()
    phase = make_ast_smells_phase(spec)

    mock_lang = MagicMock()
    mock_lang.file_finder.return_value = ["/tmp/test.cs"]
    # ``zone_map`` is a required protocol member; the phase reads it to strip
    # non-production files out of the population it reports.
    mock_lang.zone_map = None

    with patch(
        "amussis.languages._framework.treesitter.analysis.smells.detect_empty_catches",
        return_value=([], 1),
    ), patch(
        "amussis.languages._framework.treesitter.analysis.smells.detect_unreachable_code",
        return_value=([], 1),
    ):
        issues, potentials = phase.run("/tmp", mock_lang)
    assert issues == []
    # No findings, but one file was parsed: the denominator is the population,
    # so a clean scan is still a measurement rather than an absence of one.
    assert potentials == {"smells": 1}


def test_make_ast_smells_phase_run_with_catches_and_unreachable():
    """Run an AST smells phase that finds empty catches and unreachable code."""
    from amussis.languages._framework.treesitter.phases import make_ast_smells_phase

    spec = MagicMock()
    phase = make_ast_smells_phase(spec)

    mock_lang = MagicMock()
    mock_lang.file_finder.return_value = ["/tmp/test.cs"]
    mock_lang.zone_map = None

    catches = [{"file": "/tmp/test.cs", "line": 10, "type": "catch"}]
    unreachable = [{"file": "/tmp/test.cs", "line": 20, "after": "return"}]

    with patch(
        "amussis.languages._framework.treesitter.analysis.smells.detect_empty_catches",
        return_value=(catches, 1),
    ), patch(
        "amussis.languages._framework.treesitter.analysis.smells.detect_unreachable_code",
        return_value=(unreachable, 1),
    ):
        issues, potentials = phase.run("/tmp", mock_lang)

    assert len(issues) == 2
    # One file parsed, two rules fired: the denominator is the population keyed
    # on the detector id the issues carry, never a per-rule finding count.
    assert potentials == {"smells": 1}
    # Check issue content
    assert issues[0]["detector"] == "smells"
    assert "empty_catch" in issues[0]["id"]
    assert issues[1]["detector"] == "smells"
    assert "unreachable_code" in issues[1]["id"]


def test_make_cohesion_phase_run_with_entries():
    """Run a cohesion phase that finds low-cohesion files."""
    from amussis.languages._framework.treesitter.phases import make_cohesion_phase

    spec = MagicMock()
    phase = make_cohesion_phase(spec)

    mock_lang = MagicMock()
    mock_lang.file_finder.return_value = ["/tmp/big_file.cs"]
    mock_lang.zone_map = None

    entries = [{
        "file": "/tmp/big_file.cs",
        "families": ["network", "database", "ui", "auth"],
        "component_count": 4,
        "function_count": 20,
    }]

    with patch(
        "amussis.languages._framework.treesitter.analysis.cohesion.detect_responsibility_cohesion",
        return_value=(entries, 1),
    ):
        issues, potentials = phase.run("/tmp", mock_lang)

    assert len(issues) == 1
    assert potentials["responsibility_cohesion"] == 1
    assert issues[0]["detector"] == "responsibility_cohesion"
    assert "disconnected function clusters" in issues[0]["summary"]
    assert issues[0]["detail"]["cluster_count"] == 4
    assert issues[0]["detail"]["family"] == "network, database, ui, auth"


def test_make_unused_imports_phase_run_with_entries():
    """Run an unused imports phase that finds unused imports."""
    from amussis.languages._framework.treesitter.phases import (
        make_unused_imports_phase,
    )

    spec = MagicMock()
    phase = make_unused_imports_phase(spec)

    mock_lang = MagicMock()
    mock_lang.file_finder.return_value = ["/tmp/test.go"]
    mock_lang.zone_map = None

    entries = [
        {"file": "/tmp/test.go", "line": 3, "name": "fmt"},
        {"file": "/tmp/test.go", "line": 4, "name": "os"},
    ]

    with patch(
        "amussis.languages._framework.treesitter.analysis.unused_imports.detect_unused_imports",
        return_value=(entries, 1),
    ):
        issues, potentials = phase.run("/tmp", mock_lang)

    assert len(issues) == 2
    # Two unused imports in one file: the denominator is that one parsed file,
    # keyed on the ``unused`` detector id the issues carry.
    assert potentials == {"unused": 1}
    assert issues[0]["detector"] == "unused"
    assert "fmt" in issues[0]["summary"]
    assert "os" in issues[1]["summary"]


def test_all_treesitter_phases_returns_empty_when_unavailable():
    """When tree-sitter is not installed, return empty list."""
    with patch(
        "amussis.languages._framework.treesitter.is_available",
        return_value=False,
    ):
        from amussis.languages._framework.treesitter.phases import (
            all_treesitter_phases,
        )
        result = all_treesitter_phases("go")
    assert result == []


def test_all_treesitter_phases_returns_empty_for_unknown_spec():
    """When spec_name is not in TREESITTER_SPECS, return empty list."""
    with patch(
        "amussis.languages._framework.treesitter.is_available",
        return_value=True,
    ), patch(
        "amussis.languages._framework.treesitter.get_spec",
        return_value=None,
    ):
        from amussis.languages._framework.treesitter.phases import (
            all_treesitter_phases,
        )
        result = all_treesitter_phases("nonexistent_lang")
    assert result == []


def test_all_treesitter_phases_includes_imports_when_import_query():
    """When spec has import_query, result includes unused imports phase."""
    mock_spec = MagicMock()
    mock_spec.function_query = "(some_query)"
    mock_spec.import_query = "(import_query)"

    with patch(
        "amussis.languages._framework.treesitter.is_available",
        return_value=True,
    ), patch(
        "amussis.languages._framework.treesitter.get_spec",
        return_value=mock_spec,
    ):
        from amussis.languages._framework.treesitter.phases import (
            all_treesitter_phases,
        )
        result = all_treesitter_phases("test_lang")

    assert len(result) == 3
    labels = [p.label for p in result]
    assert "AST smells" in labels
    assert "Responsibility cohesion" in labels
    assert "Unused imports" in labels


def test_all_treesitter_phases_excludes_imports_when_no_import_query():
    """When spec has no import_query, result excludes unused imports phase."""
    mock_spec = MagicMock()
    mock_spec.function_query = "(some_query)"
    mock_spec.import_query = ""

    with patch(
        "amussis.languages._framework.treesitter.is_available",
        return_value=True,
    ), patch(
        "amussis.languages._framework.treesitter.get_spec",
        return_value=mock_spec,
    ):
        from amussis.languages._framework.treesitter.phases import (
            all_treesitter_phases,
        )
        result = all_treesitter_phases("test_lang")

    assert len(result) == 2
    labels = [p.label for p in result]
    assert "AST smells" in labels
    assert "Responsibility cohesion" in labels
    assert "Unused imports" not in labels


# ── Shipped phase metadata ────────────────────────────────────


def test_every_shipped_phase_declares_the_detector_ids_it_emits():
    """Invariant 1 at the phase layer: a crashed phase must name real ids.

    The ids are what ``record_phase_failure`` publishes coverage under, so a
    shipped phase that omits them would let its crash look clean. Every phase
    here is instantiated from its shipped factory or config directly -- never
    through ``available_langs()`` -- so import-order mutation of the global
    plugin registry cannot change what this audit sees. The expected ids are
    the phases' own emitted potential keys, not registry membership: generic
    tool/framework ids (``golangci_lint``, ``astro``, ...) are not in the
    static detector catalog and adding them is a non-goal.
    """
    from amussis.languages._framework.frameworks.phases import framework_phases
    from amussis.languages._framework.generic_parts.tool_factories import (
        make_tool_phase,
    )
    from amussis.languages._framework.generic_support.structural import (
        _make_coupling_phase,
        _make_structural_phase,
    )
    from amussis.languages._framework.treesitter import JS_SPEC
    from amussis.languages._framework.treesitter.phases import (
        make_ast_smells_phase,
        make_cohesion_phase,
        make_unused_imports_phase,
    )
    from amussis.languages.csharp import CSharpConfig
    from amussis.languages.cxx import CxxConfig
    from amussis.languages.dart import DartConfig
    from amussis.languages.gdscript import GdscriptConfig
    from amussis.languages.go import GoConfig
    from amussis.languages.python import PythonConfig
    from amussis.languages.rust import RustConfig
    from amussis.languages.typescript import TypeScriptConfig

    # Shared factories: one phase per detector family.
    expected_shared = {
        "Test coverage": {"test_coverage"},
        "Security": {"security"},
        "Signature analysis": {"signature"},
        "Subjective review": {"subjective_review"},
        "Duplicates": {"dupes"},
        "Boilerplate duplication": {"boilerplate_duplication"},
    }
    shared = [factory() for factory in SHARED_PHASE_FACTORIES.values()]
    assert {phase.label: set(phase.detector_ids) for phase in shared} == expected_shared

    tail = shared_subjective_duplicates_tail()
    assert [phase.label for phase in tail] == [
        "Subjective review",
        "Boilerplate duplication",
        "Duplicates",
    ]
    assert all(
        set(phase.detector_ids) == expected_shared[phase.label] for phase in tail
    )

    # Generic factories. The generic structural phase emits flat-directory
    # findings but never prop findings; only the Python/TS dedicated phases
    # add ``props``.
    for phase in (_make_structural_phase(), _make_structural_phase(JS_SPEC)):
        assert set(phase.detector_ids) == {"structural", "flat_dirs"}
    assert set(_make_coupling_phase(lambda _path: {}).detector_ids) == {
        "single_use",
        "cycles",
        "orphaned",
    }
    tool_phase = make_tool_phase(
        "golangci-lint", "golangci-lint", "golangci", "golangci_lint", 2
    )
    assert tool_phase.detector_ids == ("golangci_lint",)

    treesitter = {
        phase.label: set(phase.detector_ids)
        for phase in (
            make_ast_smells_phase(JS_SPEC),
            make_cohesion_phase(JS_SPEC),
            make_unused_imports_phase(JS_SPEC),
        )
    }
    assert treesitter == {
        "AST smells": {"smells"},
        "Responsibility cohesion": {"responsibility_cohesion"},
        "Unused imports": {"unused"},
    }

    # Framework wrappers copy their wrapped phase's metadata; no id is lost.
    assert {
        phase.label: set(phase.detector_ids)
        for phase in framework_phases("typescript")
    } == {
        "Next.js framework smells": {"nextjs"},
        "Next.js lint": {"next_lint"},
        "Astro framework smells": {"astro"},
        "Svelte framework smells": {"svelte"},
        "Vue framework smells": {"vue"},
    }

    # Every phase in a shipped full-language config declares ids.
    configs = [
        PythonConfig(),
        TypeScriptConfig(),
        RustConfig(),
        GoConfig(),
        CSharpConfig(),
        CxxConfig(),
        DartConfig(),
        GdscriptConfig(),
    ]
    undeclared = [
        f"{config.name}:{phase.label}"
        for config in configs
        for phase in config.phases
        if not phase.detector_ids
    ]
    assert undeclared == []

    # Exact structural ids, including the two dedicated phases that emit props.
    for config in (PythonConfig(), TypeScriptConfig()):
        structural = next(
            phase for phase in config.phases if phase.label == "Structural analysis"
        )
        assert set(structural.detector_ids) == {
            "structural",
            "flat_dirs",
            "props",
        }, config.name
    for config in (
        RustConfig(),
        GoConfig(),
        CSharpConfig(),
        CxxConfig(),
        DartConfig(),
        GdscriptConfig(),
    ):
        structural = next(
            phase for phase in config.phases if phase.label == "Structural analysis"
        )
        assert set(structural.detector_ids) == {
            "structural",
            "flat_dirs",
        }, config.name

    # The field stays additive: a third-party phase may omit metadata and
    # keeps the legacy label-keyed failure record.
    custom = DetectorPhase("Custom detector", lambda _path, _lang: ([], {}))
    assert custom.detector_ids == ()
