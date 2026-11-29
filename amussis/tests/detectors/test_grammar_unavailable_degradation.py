"""A missing tree-sitter grammar must be reported, never scored as clean.

``detect_*`` returned ``[]`` when the grammar could not be initialised, which is
the same observable result as "these files have no findings" -- the scan raised
its score for code it never parsed. The contract is now: raise
:class:`GrammarUnavailable` out of the analysis modules, catch it in the phase
factories, and record reduced detector coverage naming the grammar. A grammar
that *is* present must still produce its normal findings and no coverage record,
so the warning cannot become always-on noise.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import amussis.languages._framework.treesitter.analysis.cohesion as cohesion_mod
import amussis.languages._framework.treesitter.analysis.complexity_shared as complexity_shared_mod
import amussis.languages._framework.treesitter.analysis.smells as smells_mod
import amussis.languages._framework.treesitter.analysis.unused_imports as unused_imports_mod
from amussis.base.exception_sets import GrammarUnavailable
from amussis.engine.detectors.base import ComplexitySignal
from amussis.engine.detectors.complexity import detect_complexity
from amussis.languages._framework.generic_support.structural import (
    _make_structural_phase,
)
from amussis.languages._framework.treesitter import (
    PARSE_INIT_ERRORS,
    JS_SPEC,
    is_available,
    make_ast_smells_phase,
    make_cohesion_phase,
    make_unused_imports_phase,
)

# The parse cache confines reads to the project root; the fixture tree is that
# root here, exactly as it is for a real scan.
pytestmark = pytest.mark.usefixtures("set_project_root")

# The degradation path is profile-independent (it patches the grammar getter),
# so it runs in both profiles -- including ``pytest-core``, where a missing
# grammar is the real condition. Only tests whose premise is "a grammar is
# present" need the pack; the CI core job installs no extras, so those skip
# rather than fail there, and each nodeid is registered in dev/expected_skips.toml.
# ``test_structural_phase_reports_missing_grammar`` is not one of them: it forces
# ``is_available()`` on, so it exercises the failure path in either profile.
_REQUIRES_PACK = pytest.mark.skipif(
    not is_available(), reason="tree-sitter-language-pack not installed"
)

class _Lang:
    """Minimal language runtime for the phase factories."""

    def __init__(self, files: list[str]) -> None:
        self._files = files
        self.detector_coverage: dict[str, dict] = {}
        self.coverage_warnings: list[dict] = []
        self.large_threshold = 500
        self.complexity_threshold = 15
        self.complexity_map: dict[str, int] = {}
        self.zone_map = None

    def file_finder(self, _path: Path) -> list[str]:
        return list(self._files)

def _raise_grammar_error(_grammar):
    raise RuntimeError("boom")

def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)

# ── fixtures ────────────────────────────────────────────────────────────────

def _smelly_js(tmp_path: Path) -> list[str]:
    return [
        _write(
            tmp_path / "app.js",
            "import { unusedThing } from './x';\n"
            "import { usedThing } from './y';\n"
            "export function alpha(x) { try { return usedThing(x); } catch (e) {} }\n"
            "export function beta(x) { return x + 1; }\n",
        )
    ]

def _clean_js(tmp_path: Path) -> list[str]:
    return [
        _write(
            tmp_path / "clean.js",
            "import { usedThing } from './y';\n"
            "export function alpha(x) { return usedThing(x); }\n",
        )
    ]

def _cohesive_js(tmp_path: Path) -> list[str]:
    """Ten functions in five disconnected call pairs, >200 LOC."""
    lines: list[str] = []
    for index in range(10):
        partner = index ^ 1
        lines.append(f"export function f{index}(x) {{")
        lines.append(f"  if (x) {{ return f{partner}(x - 1); }}")
        for step in range(18):
            lines.append(f"  x = x + {step};")
        lines.append("  return x;")
        lines.append("}")
    return [_write(tmp_path / "cohesion.js", "\n".join(lines) + "\n")]

def _deeply_nested_js(tmp_path: Path) -> list[str]:
    """Twenty nesting levels plus eight parameters: structural score >= 50."""
    lines = ["export function deep(a, b, c, d, e, f, g, h) {"]
    for depth in range(20):
        lines.append("  " * (depth + 1) + "if (a) {")
    for step in range(30):
        lines.append("  " * 21 + f"a = a + {step};")
    for depth in reversed(range(20)):
        lines.append("  " * (depth + 1) + "}")
    lines.append("}")
    return [_write(tmp_path / "deep.js", "\n".join(lines) + "\n")]

def _todo_js(tmp_path: Path) -> list[str]:
    """Twenty-five TODO comments over 40 LOC: score 50 with the regex signal only."""
    lines = ["export function todo(x) {"] + ["  // TODO: fix" for _ in range(25)]
    lines += [f"  x = x + {step};" for step in range(20)]
    lines.append("  return x;")
    lines.append("}")
    return [_write(tmp_path / "todo.js", "\n".join(lines) + "\n")]

def _coverage_records(lang: _Lang, detector: str) -> list[dict]:
    return [
        warning
        for warning in lang.coverage_warnings
        if warning.get("detector") == detector
    ]

# ── the analysis modules themselves ─────────────────────────────────────────

_ANALYSIS_CALLS = {
    "smells": (smells_mod, lambda files: smells_mod.detect_empty_catches(files, JS_SPEC)),
    "cohesion": (
        cohesion_mod,
        lambda files: cohesion_mod.detect_responsibility_cohesion(files, JS_SPEC),
    ),
    "unused_imports": (
        unused_imports_mod,
        lambda files: unused_imports_mod.detect_unused_imports(files, JS_SPEC),
    ),
    "complexity_shared": (
        complexity_shared_mod,
        lambda _files: complexity_shared_mod._ensure_parser({}, JS_SPEC),
    ),
}

@pytest.mark.parametrize("module_name", sorted(_ANALYSIS_CALLS))
def test_analysis_module_raises_instead_of_returning_empty(
    module_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``[]`` here is the silent zero: the caller cannot tell "clean" from "did not run"."""
    module, call = _ANALYSIS_CALLS[module_name]
    monkeypatch.setattr(module, "_get_parser", _raise_grammar_error)

    with pytest.raises(GrammarUnavailable) as excinfo:
        call(_smelly_js(tmp_path))

    assert excinfo.value.grammar == "javascript"
    assert isinstance(excinfo.value.cause, RuntimeError)

def test_missing_grammar_name_is_mapped_to_grammar_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name the pack does not ship raises ``LookupError``, not one of ``PARSE_INIT_ERRORS``.

    Unmapped it escaped the detector entirely and crashed the scan with exit 1.
    """

    def _lookup_failure(_grammar):
        raise LookupError("Could not find language library for javascript")

    monkeypatch.setattr(smells_mod, "_get_parser", _lookup_failure)

    with pytest.raises(GrammarUnavailable) as excinfo:
        smells_mod.detect_empty_catches(_smelly_js(tmp_path), JS_SPEC)

    assert isinstance(excinfo.value.cause, LookupError)

def test_grammar_unavailable_is_outside_parse_init_errors() -> None:
    """A ``RuntimeError`` base would be swallowed by the handlers being replaced."""
    assert not issubclass(GrammarUnavailable, PARSE_INIT_ERRORS)
    assert not issubclass(GrammarUnavailable, RuntimeError)

# ── AST smells phase ────────────────────────────────────────────────────────

def test_ast_smells_phase_reports_missing_grammar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smells_mod, "_get_parser", _raise_grammar_error)
    lang = _Lang(_smelly_js(tmp_path))

    issues, potentials = make_ast_smells_phase(JS_SPEC).run(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["smells"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "grammar_unavailable"
    assert "javascript" in record["summary"]
    assert _coverage_records(lang, "smells"), "warning channel must carry it too"

@_REQUIRES_PACK
def test_ast_smells_phase_keeps_findings_when_grammar_present(tmp_path: Path) -> None:
    lang = _Lang(_smelly_js(tmp_path))

    issues, potentials = make_ast_smells_phase(JS_SPEC).run(tmp_path, lang)

    assert [issue["detector"] for issue in issues] == ["smells"]
    assert potentials["smells"] == 1
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

# ── cohesion phase ──────────────────────────────────────────────────────────

def test_cohesion_phase_reports_missing_grammar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cohesion_mod, "_get_parser", _raise_grammar_error)
    lang = _Lang(_cohesive_js(tmp_path))

    issues, potentials = make_cohesion_phase(JS_SPEC).run(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["responsibility_cohesion"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "grammar_unavailable"
    assert "javascript" in record["summary"]
    assert _coverage_records(lang, "responsibility_cohesion")

@_REQUIRES_PACK
def test_cohesion_phase_keeps_findings_when_grammar_present(tmp_path: Path) -> None:
    lang = _Lang(_cohesive_js(tmp_path))

    issues, potentials = make_cohesion_phase(JS_SPEC).run(tmp_path, lang)

    assert [issue["detector"] for issue in issues] == ["responsibility_cohesion"]
    assert potentials["responsibility_cohesion"] == 1
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

# ── unused imports phase ────────────────────────────────────────────────────

def test_unused_imports_phase_reports_missing_grammar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(unused_imports_mod, "_get_parser", _raise_grammar_error)
    lang = _Lang(_smelly_js(tmp_path))

    issues, potentials = make_unused_imports_phase(JS_SPEC).run(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["unused"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "grammar_unavailable"
    assert "javascript" in record["summary"]
    assert _coverage_records(lang, "unused")

@_REQUIRES_PACK
def test_unused_imports_phase_keeps_findings_when_grammar_present(
    tmp_path: Path,
) -> None:
    lang = _Lang(_smelly_js(tmp_path))

    issues, potentials = make_unused_imports_phase(JS_SPEC).run(tmp_path, lang)

    assert [issue["detector"] for issue in issues] == ["unused"]
    assert potentials["unused"] == 1
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

# ── structural phase ────────────────────────────────────────────────────────

def test_structural_phase_reports_missing_grammar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # ``_make_structural_phase`` only wires the tree-sitter computes inside
    # ``if is_available():``, so force that branch on: this test is about a
    # grammar failing, not about whether the pack happens to be installed.
    monkeypatch.setattr(
        "amussis.languages._framework.treesitter.is_available", lambda: True
    )
    monkeypatch.setattr(complexity_shared_mod, "_get_parser", _raise_grammar_error)
    # The same phase also runs the god-class extractor, which parses with its own
    # unguarded ``_get_parser`` call and swallows a missing grammar into ``[]``
    # (a separate residual defect). Stub it out so this test isolates the
    # complexity-signal path it is named for instead of depending on that swallow.
    monkeypatch.setattr(
        "amussis.languages._framework.generic_support.structural._make_god_extractor",
        lambda *_args: (lambda _path: []),
    )
    lang = _Lang(_deeply_nested_js(tmp_path))

    issues, _potentials = _make_structural_phase(JS_SPEC).run(tmp_path, lang)

    assert issues == []
    record = lang.detector_coverage["structural"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "grammar_unavailable_complexity_signals"
    assert "javascript" in record["summary"]
    assert len(_coverage_records(lang, "structural")) == 1

@_REQUIRES_PACK
def test_structural_phase_keeps_findings_when_grammar_present(tmp_path: Path) -> None:
    lang = _Lang(_deeply_nested_js(tmp_path))

    issues, _potentials = _make_structural_phase(JS_SPEC).run(tmp_path, lang)

    assert [issue["detector"] for issue in issues] == ["structural"]
    assert "complexity score" in issues[0]["summary"]
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

def test_structural_phase_with_native_signals_never_touches_the_grammar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pins the blast radius: a native/regex signal list cannot raise ``GrammarUnavailable``.

    The five tree-sitter computes are only wired by ``generic_support``; the
    command-side signal lists (and Python's ``compute_nesting_depth``) are
    token/regex based. If a tree-sitter compute is ever added to one of those,
    this assertion fails instead of the scan silently losing a signal.
    """

    def _unexpected(_grammar):
        raise AssertionError("a native signal list must not initialise a grammar")

    monkeypatch.setattr(complexity_shared_mod, "_get_parser", _unexpected)
    lang = _Lang(_todo_js(tmp_path))

    issues, _potentials = _make_structural_phase(None).run(tmp_path, lang)

    assert [issue["detector"] for issue in issues] == ["structural"]
    assert issues[0]["detail"]["complexity_signals"] == ["25 TODOs"]
    assert lang.detector_coverage == {}

# ── detect_complexity is a public contract ──────────────────────────────────

def _raising_signal() -> ComplexitySignal:
    def _compute(_content, _lines, *, _filepath: str = ""):
        raise GrammarUnavailable("javascript", RuntimeError("boom"))

    return ComplexitySignal(
        "nesting_depth", None, weight=3, threshold=4, compute=_compute
    )

def _todo_signal() -> ComplexitySignal:
    return ComplexitySignal(
        "TODOs", r"(?://|#|--|/\*)\s*(?:TODO|FIXME|HACK|XXX)", weight=2, threshold=0
    )

def test_detect_complexity_degrades_instead_of_raising(tmp_path: Path) -> None:
    """Callers must not have to remember a wrapper to avoid crashing the scan."""
    files = _todo_js(tmp_path)
    seen: list[GrammarUnavailable] = []

    entries, _count = detect_complexity(
        tmp_path,
        signals=[_raising_signal(), _todo_signal()],
        file_finder=lambda _path: files,
        threshold=15,
        min_loc=10,
        on_grammar_unavailable=seen.append,
    )

    assert [error.grammar for error in seen] == ["javascript"]
    assert entries, "the native signal must still report"
    assert entries[0]["signals"] == ["25 TODOs"]

def test_detect_complexity_warns_when_no_callback_is_given(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    files = _todo_js(tmp_path)

    with caplog.at_level("WARNING"):
        detect_complexity(
            tmp_path,
            signals=[_raising_signal()],
            file_finder=lambda _path: files,
            threshold=15,
            min_loc=10,
        )

    assert any(
        "nesting_depth" in record.getMessage() and "javascript" in record.getMessage()
        for record in caplog.records
    ), caplog.text

def test_record_reaches_the_persisted_scan_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record must survive persistence, or it is still invisible to the user."""
    from amussis.app.commands.scan.coverage import persist_scan_coverage
    from amussis.app.commands.scan.reporting.integrity_report import (
        _coverage_reduction_warnings,
    )

    monkeypatch.setattr(smells_mod, "_get_parser", _raise_grammar_error)
    lang = _Lang(_smelly_js(tmp_path))
    lang.name = "javascript"
    make_ast_smells_phase(JS_SPEC).run(tmp_path, lang)

    state: dict = {}
    persist_scan_coverage(state, lang)

    persisted = state["scan_coverage"]["javascript"]["detectors"]["smells"]
    assert persisted["status"] == "reduced"
    assert persisted["reason"] == "grammar_unavailable"

    warnings = _coverage_reduction_warnings(state, lang)
    assert any("AST smells" in line and "javascript" in line for line in warnings), warnings


def test_record_marks_the_scoring_dimension_reduced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record must key a registered detector, or the score reads as clean.

    ``apply_scan_coverage_to_dimension_scores`` annotates a dimension only when
    the record's ``detector`` matches a key in that dimension's ``detectors``
    mapping, and those keys are registry ids. Keying the record by the phase
    label (``"AST smells"``) printed the warning but left the dimension at full
    confidence -- the same silent-clean reading the fix exists to remove.
    """
    from amussis.app.commands.scan.coverage import persist_scan_coverage
    from amussis.engine._scoring.state_coverage import (
        apply_scan_coverage_to_dimension_scores,
    )

    monkeypatch.setattr(smells_mod, "_get_parser", _raise_grammar_error)
    lang = _Lang(_smelly_js(tmp_path))
    lang.name = "javascript"
    make_ast_smells_phase(JS_SPEC).run(tmp_path, lang)

    state: dict = {}
    persist_scan_coverage(state, lang)

    dimension_scores = {
        "Code quality": {
            "score": 100.0,
            "detectors": {"smells": {"potential": 1, "pass_rate": 1.0}},
        }
    }
    apply_scan_coverage_to_dimension_scores(state, dimension_scores=dimension_scores)

    smells = dimension_scores["Code quality"]["detectors"]["smells"]
    assert smells["coverage_status"] == "reduced"
    assert smells["coverage_confidence"] == 0.0
    assert "javascript" in smells["coverage_summary"]
    assert dimension_scores["Code quality"]["coverage_status"] == "reduced"

# ── a clean scan stays quiet ────────────────────────────────────────────────

@pytest.mark.parametrize(
    "factory",
    [make_ast_smells_phase, make_cohesion_phase, make_unused_imports_phase],
    ids=["ast_smells", "cohesion", "unused_imports"],
)
@_REQUIRES_PACK
def test_clean_scan_records_no_coverage_warning(
    factory, tmp_path: Path
) -> None:
    """An always-on warning is as useless as a silent zero."""
    lang = _Lang(_clean_js(tmp_path))

    issues, _potentials = factory(JS_SPEC).run(tmp_path, lang)

    assert issues == []
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []
