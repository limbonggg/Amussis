"""Tree-sitter phase factories for language plugins.

Each factory takes a ``TreeSitterLangSpec`` and returns a ``DetectorPhase``.
All phases resolve ``lang.file_finder`` at runtime.

Used by both generic plugins (via ``generic.py``) and full plugins (C#, Dart,
GDScript, TypeScript) that want tree-sitter-powered detection without
duplicating the phase construction logic.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from amussis.base.optional_deps import TREESITTER_EXTRAS_HINT
from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import Issue, make_issue
from amussis.engine.contracts.zones import adjust_potential
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.smell_contracts import normalize_smell_matches
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorPhase,
)
from amussis.languages._framework.treesitter.types import GrammarUnavailable

if TYPE_CHECKING:
    from amussis.languages._framework.base.types import LangRuntimeContract
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

GRAMMAR_UNAVAILABLE_REASON = "grammar_unavailable"
UNUSED_IMPORTS_UNSUPPORTED_REASON = "lang_not_supported"


class _PhaseIdentity(NamedTuple):
    """Registered detector id paired with the phase's human-facing label."""

    detector: str
    label: str


_SMELLS_PHASE = _PhaseIdentity("smells", "AST smells")
_COHESION_PHASE = _PhaseIdentity("responsibility_cohesion", "Responsibility cohesion")
_UNUSED_PHASE = _PhaseIdentity("unused", "Unused imports")


def _phase_file_list(path: Path, lang: LangRuntimeContract) -> list[str]:
    """Resolve the language's files when a file-finder is configured."""
    finder = lang.file_finder
    return finder(path) if finder is not None else []


def _record_grammar_unavailable(
    lang: LangRuntimeContract,
    *,
    detector: str,
    label: str,
    error: GrammarUnavailable,
) -> None:
    """Report a grammar that could not be initialised as one coverage gap.

    A detector that cannot parse a language's files must not report zero
    findings: that result is indistinguishable from "these files are clean" and
    raises the score for a scan that never looked. The record names the missing
    grammar so the warning is actionable, and it is written to both channels
    (``detector_coverage`` for the dimension scores, ``coverage_warnings`` for
    the persisted scan-level warnings) exactly like the parse-failure record.

    ``detector`` is the *registered* detector id (``smells``, ``unused``,
    ``responsibility_cohesion``), the same key ``_record_tool_failure_coverage``
    uses: ``apply_scan_coverage_to_dimension_scores`` only annotates a dimension
    whose ``detectors`` mapping contains that key, so a phase label here would
    print the warning but leave the dimension reading as fully covered.
    ``label`` is the human name for the message text.
    """
    if not isinstance(getattr(lang, "detector_coverage", None), dict):
        return

    grammar = str(error.grammar)
    cause = f" ({error.cause})" if error.cause is not None else ""
    summary = (
        f"{label} did not run for the '{grammar}' grammar: tree-sitter could not "
        f"initialise it{cause}."
    )
    record = DetectorCoverageStatus(
        detector=detector,
        status="reduced",
        confidence=0.0,
        summary=summary,
        impact=(
            f"{label} findings for {grammar} files are missing from this scan; "
            "their clean result is not evidence of clean code."
        ),
        remediation=(
            f"Install a tree-sitter build that ships the {grammar} grammar "
            f"({TREESITTER_EXTRAS_HINT}) and rerun scan."
        ),
        reason=GRAMMAR_UNAVAILABLE_REASON,
    )
    _record_detector_coverage(lang, record)

def _record_parse_read_failures(
    lang: LangRuntimeContract, detector: str, label: str
) -> None:
    """Report files the tree-sitter cache could not read as one coverage gap.

    Without this, an unreadable file produced exactly the same result as a file
    with no findings. The record is written under the phase's own registered
    detector id: ``apply_scan_coverage_to_dimension_scores`` only annotates a
    dimension whose ``detectors`` mapping contains that key, and merge treats an
    id no phase declares as no loss at all - so a synthetic id left every real
    detector "confirmed" and its prior findings on unreadable files were
    auto-resolved as scan-absent. Every tree-sitter phase reports the full
    failure set (the scan-scoped cache keeps it until the next scan resets it):
    one phase cannot speak for its siblings, and identical summaries merge
    without duplicating the count. A clean scan records nothing.
    """
    from amussis.languages._framework.treesitter.imports.cache import (
        current_parse_tree_cache,
    )

    if not isinstance(getattr(lang, "detector_coverage", None), dict):
        return

    cache = current_parse_tree_cache()
    failures = cache.read_failures()
    cache.trim()
    if not failures:
        return

    paths = sorted(failures)
    count = len(paths)
    kinds = ", ".join(sorted(set(failures.values())))
    summary = (
        f"{count} file{'s' if count != 1 else ''} could not be read for tree-sitter "
        f"analysis ({kinds}); first: {paths[0]}."
    )
    record = DetectorCoverageStatus(
        detector=detector,
        status="reduced",
        confidence=0.5,
        summary=summary,
        impact=(
            f"{label} findings in these files are missing from this scan; "
            "their absence is not evidence that the code is clean."
        ),
        remediation=(
            "Fix the file permissions or remove the broken path, then rerun scan."
        ),
        reason="unreadable_file",
    )
    _record_detector_coverage(lang, record)


def _record_unused_imports_unsupported(
    lang: LangRuntimeContract, spec: TreeSitterLangSpec
) -> None:
    """Report a language whose imports the unused detector cannot decide.

    Returning ``([], 0)`` for a grammar that binds a whole library (Dart)
    reads downstream as a clean result from a detector that never looked.
    The phase still runs so this record can say so; the detector id is the
    registered ``unused`` one so the reduction is attributed to that detector.
    """
    if not isinstance(getattr(lang, "detector_coverage", None), dict):
        return
    grammar = str(getattr(spec, "grammar", "") or "this language")
    record = DetectorCoverageStatus(
        detector="unused",
        status="reduced",
        confidence=0.0,
        summary=(
            f"Unused imports did not run for the '{grammar}' grammar: import "
            "usage cannot be decided from syntax alone."
        ),
        impact=(
            f"Unused import findings for {grammar} files are missing from this "
            "scan; their clean result is not evidence of clean code."
        ),
        remediation=(
            "Use the language's native analyzer for unused imports; no "
            "Amussis action can recover this signal."
        ),
        reason=UNUSED_IMPORTS_UNSUPPORTED_REASON,
    )
    _record_detector_coverage(lang, record)


def _group_files_by_spec(
    file_list: list[str],
    spec: TreeSitterLangSpec,
    spec_for_file: Callable[[str], TreeSitterLangSpec] | None,
) -> list[tuple[TreeSitterLangSpec, list[str]]]:
    """Assign each discovered file to exactly one grammar/query specification."""
    groups: dict[int, tuple[TreeSitterLangSpec, list[str]]] = {}
    for filepath in file_list:
        file_spec = spec_for_file(filepath) if spec_for_file else spec
        group = groups.setdefault(id(file_spec), (file_spec, []))
        group[1].append(filepath)
    return list(groups.values())


def _record_grammar_skip(
    lang: LangRuntimeContract,
    *,
    detector: str,
    label: str,
    phase_label: str,
    error: GrammarUnavailable,
) -> None:
    """Record one grammar's reduced coverage and its operator-facing log line."""
    _record_grammar_unavailable(lang, detector=detector, label=label, error=error)
    log(f"         {phase_label} skipped for {error.grammar}: {error.cause}")


def _finish_treesitter_phase(
    lang: LangRuntimeContract,
    issues: list[Issue],
    phase: _PhaseIdentity,
    scanned: int,
) -> tuple[list[Issue], dict[str, int]]:
    """Apply the shared potential/read-failure tail every tree-sitter phase uses."""
    potentials: dict[str, int] = {}
    population = adjust_potential(lang.zone_map, scanned)
    if population > 0:
        potentials[phase.detector] = population
    _record_parse_read_failures(lang, phase.detector, phase.label)
    return issues, potentials


def make_ast_smells_phase(
    spec: TreeSitterLangSpec,
    *,
    spec_for_file: Callable[[str], TreeSitterLangSpec] | None = None,
) -> DetectorPhase:
    """Create an AST smells phase: empty catches + unreachable code."""

    def run(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        from amussis.languages._framework.treesitter.analysis.smells import (
            detect_smells_single_pass,
        )

        groups = _group_files_by_spec(_phase_file_list(path, lang), spec, spec_for_file)
        issues: list[Issue] = []

        catch_entries: list[dict] = []
        unreachable_entries: list[dict] = []
        scanned = 0
        for file_spec, files in groups:
            try:
                group_catches, group_unreachable, group_checked = (
                    detect_smells_single_pass(files, file_spec)
                )
            except GrammarUnavailable as error:
                _record_grammar_skip(
                    lang,
                    detector="smells",
                    label="AST smells",
                    phase_label="AST smells",
                    error=error,
                )
                continue
            catch_entries.extend(group_catches)
            unreachable_entries.extend(group_unreachable)
            scanned += group_checked

        catches = normalize_smell_matches(
            catch_entries,
            content_key="type",
            default_content="catch",
        )
        for match in catches:
            issues.append(make_issue(
                "smells", match.file, "empty_catch",
                tier=3, confidence="high",
                summary=f"Empty {match.content} — swallows errors silently",
                detail={"line": match.line},
            ))
        if catches:
            log(f"         empty catch blocks: {len(catches)}")

        unreachable = normalize_smell_matches(
            unreachable_entries,
            content_key="after",
            default_content="return",
        )
        for match in unreachable:
            issues.append(make_issue(
                "smells", match.file, "unreachable_code",
                tier=3, confidence="high",
                summary=f"Unreachable code after {match.content}",
                detail={"line": match.line},
            ))
        if unreachable:
            log(f"         unreachable code: {len(unreachable)}")

        return _finish_treesitter_phase(lang, issues, _SMELLS_PHASE, scanned)

    return DetectorPhase("AST smells", run, detector_ids=("smells",))


def make_cohesion_phase(
    spec: TreeSitterLangSpec,
    *,
    spec_for_file: Callable[[str], TreeSitterLangSpec] | None = None,
) -> DetectorPhase:
    """Create a responsibility cohesion phase."""

    def run(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        from amussis.languages._framework.treesitter.analysis.cohesion import (
            detect_responsibility_cohesion,
        )

        groups = _group_files_by_spec(_phase_file_list(path, lang), spec, spec_for_file)
        issues: list[Issue] = []

        entries: list[dict] = []
        scanned = 0
        for file_spec, files in groups:
            try:
                group_entries, checked = detect_responsibility_cohesion(files, file_spec)
            except GrammarUnavailable as error:
                _record_grammar_skip(
                    lang,
                    detector="responsibility_cohesion",
                    label="Responsibility cohesion",
                    phase_label="responsibility cohesion",
                    error=error,
                )
                continue
            entries.extend(group_entries)
            scanned += checked
        for e in entries:
            families = ", ".join(e["families"][:4])
            issues.append(make_issue(
                "responsibility_cohesion", e["file"],
                "cohesion",
                tier=3, confidence="medium",
                summary=(
                    f"{e['component_count']} disconnected function clusters "
                    f"({e['function_count']} functions) — likely mixed responsibilities"
                ),
                detail={
                    "cluster_count": e["component_count"],
                    "family": families,
                    "families": e["families"],
                },
            ))
        if entries:
            log(f"         low-cohesion files: {len(entries)}")

        return _finish_treesitter_phase(lang, issues, _COHESION_PHASE, scanned)

    return DetectorPhase(
        "Responsibility cohesion", run, detector_ids=("responsibility_cohesion",)
    )


def make_unused_imports_phase(spec: TreeSitterLangSpec) -> DetectorPhase:
    """Create an unused imports phase."""

    def run(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        from amussis.languages._framework.treesitter.analysis.unused_imports import (
            detect_unused_imports,
            unused_imports_supported,
        )

        if not unused_imports_supported(spec):
            _record_unused_imports_unsupported(lang, spec)
            return [], {}

        file_list = _phase_file_list(path, lang)
        issues: list[Issue] = []

        try:
            entries, scanned = detect_unused_imports(file_list, spec, scan_path=path)
        except GrammarUnavailable as error:
            _record_grammar_skip(
                lang,
                detector="unused",
                label="Unused imports",
                phase_label="unused imports",
                error=error,
            )
            entries, scanned = [], 0
        for e in entries:
            symbol = e.get("symbol")
            issue_name = f"unused_import::{symbol}" if symbol else "unused_import"
            issues.append(make_issue(
                "unused", e["file"], issue_name,
                tier=3, confidence="medium",
                summary=f"Unused import: {e['name']}",
                detail={"line": e["line"]},
            ))
        if entries:
            log(f"         unused imports: {len(entries)}")

        return _finish_treesitter_phase(lang, issues, _UNUSED_PHASE, scanned)

    return DetectorPhase("Unused imports", run, detector_ids=("unused",))


def all_treesitter_phases(spec_name: str) -> list[DetectorPhase]:
    """Return all tree-sitter-powered phases for a language plugin.

    Convenience bundle — returns AST smells, cohesion, and (when import
    query exists) unused imports.  Returns [] if tree-sitter-language-pack
    is not installed.
    """
    from amussis.languages._framework.treesitter import get_spec, is_available

    if not is_available():
        return []

    spec = get_spec(spec_name)
    if spec is None or not spec.function_query:
        return []

    phases = [
        make_ast_smells_phase(spec),
        make_cohesion_phase(spec),
    ]

    if spec.import_query:
        phases.append(make_unused_imports_phase(spec))

    return phases


__all__ = [
    "all_treesitter_phases",
    "make_ast_smells_phase",
    "make_cohesion_phase",
    "make_unused_imports_phase",
]
