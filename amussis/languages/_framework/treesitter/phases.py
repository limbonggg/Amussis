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
from typing import TYPE_CHECKING

from amussis.base.optional_deps import TREESITTER_EXTRAS_HINT
from amussis.base.output.terminal import log
from amussis.engine._state.filtering import make_issue
from amussis.engine.contracts.zones import adjust_potential
from amussis.languages._framework.base.shared_phases_helpers import (
    _coverage_to_dict,
    _record_detector_coverage,
)
from amussis.languages._framework.base.smell_contracts import normalize_smell_matches
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorPhase,
)
from amussis.languages._framework.treesitter.types import GrammarUnavailable
from amussis.state_io import Issue

if TYPE_CHECKING:
    from amussis.languages._framework.base.types import LangRuntimeContract
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

# Coverage record shared by every tree-sitter phase: an unreadable file makes all
# of them silent for that file, so one record names the parse channel rather than
# blaming whichever phase happened to drain first.
_PARSE_COVERAGE_DETECTOR = "treesitter_parse"

GRAMMAR_UNAVAILABLE_REASON = "grammar_unavailable"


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

    warnings = getattr(lang, "coverage_warnings", None)
    if isinstance(warnings, list) and not any(
        isinstance(entry, dict)
        and entry.get("detector") == detector
        and entry.get("reason") == GRAMMAR_UNAVAILABLE_REASON
        and grammar in str(entry.get("summary", ""))
        for entry in warnings
    ):
        warnings.append(_coverage_to_dict(record))

def _record_parse_read_failures(lang: LangRuntimeContract) -> None:
    """Report files the tree-sitter cache could not read as one coverage gap.

    Without this, an unreadable file produced exactly the same result as a file
    with no findings. The parse cache is scan-scoped and shared by every
    tree-sitter phase, so each phase drains the failures recorded since the
    previous drain: a phase that runs twice reports its second batch and never
    loses it, while re-reporting the same file yields an identical summary that
    ``_record_detector_coverage`` merges without duplicating the count. A clean
    scan drains nothing and records nothing.
    """
    from amussis.languages._framework.treesitter.imports.cache import (
        current_parse_tree_cache,
    )

    if not isinstance(getattr(lang, "detector_coverage", None), dict):
        return

    failures = current_parse_tree_cache().take_read_failures()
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
        detector=_PARSE_COVERAGE_DETECTOR,
        status="reduced",
        confidence=0.5,
        summary=summary,
        impact=(
            "AST smells, responsibility cohesion and unused imports exclude "
            "these files, so findings in them are missing from this scan."
        ),
        remediation=(
            "Fix the file permissions or remove the broken path, then rerun scan."
        ),
        reason="unreadable_file",
    )
    _record_detector_coverage(lang, record)

    # The persisted scan-level `warnings` list is built from `coverage_warnings`,
    # not from `detector_coverage`; the sibling framework/tool recorders write
    # both, so a gap visible in one channel is visible in the other.
    warnings = getattr(lang, "coverage_warnings", None)
    if isinstance(warnings, list) and not any(
        isinstance(entry, dict) and entry.get("detector") == _PARSE_COVERAGE_DETECTOR
        for entry in warnings
    ):
        warnings.append(_coverage_to_dict(record))

# ── Phase factories ────────────────────────────────────────


def _group_files_by_spec(
    file_list: list[str],
    spec: TreeSitterLangSpec,
    spec_for_file: Callable[[str], TreeSitterLangSpec] | None,
) -> list[tuple[TreeSitterLangSpec, list[str]]]:
    """Assign each discovered file to exactly one grammar/query specification."""
    # Resolver callables can be unhashable, so group by spec identity rather
    # than imposing a new hashability requirement on existing spec callers.
    groups: dict[int, tuple[TreeSitterLangSpec, list[str]]] = {}
    for filepath in file_list:
        file_spec = spec_for_file(filepath) if spec_for_file else spec
        group = groups.setdefault(id(file_spec), (file_spec, []))
        group[1].append(filepath)
    return list(groups.values())


def make_ast_smells_phase(
    spec: TreeSitterLangSpec,
    *,
    spec_for_file: Callable[[str], TreeSitterLangSpec] | None = None,
) -> DetectorPhase:
    """Create an AST smells phase: empty catches + unreachable code."""

    def run(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        from amussis.languages._framework.treesitter.analysis.smells import (
            detect_empty_catches,
            detect_unreachable_code,
        )

        groups = _group_files_by_spec(lang.file_finder(path), spec, spec_for_file)
        issues: list[Issue] = []
        potentials: dict[str, int] = {}

        catch_entries: list[dict] = []
        unreachable_entries: list[dict] = []
        scanned = 0
        for file_spec, files in groups:
            try:
                group_catches, catches_checked = detect_empty_catches(files, file_spec)
                group_unreachable, unreachable_checked = detect_unreachable_code(
                    files, file_spec
                )
            except GrammarUnavailable as error:
                # One missing grammar must not lose the other grammars' findings
                # (a C/C++ plugin scans both), and it must not report a clean
                # result for the files it could not parse.
                _record_grammar_unavailable(
                    lang,
                    detector="smells",
                    label="AST smells",
                    error=error,
                )
                log(f"         AST smells skipped for {error.grammar}: {error.cause}")
                continue
            catch_entries.extend(group_catches)
            unreachable_entries.extend(group_unreachable)
            # The population comes from the analyzers, never from ``len(files)``:
            # a file the parse cache could not read is in ``files`` but in
            # neither count, so it charges no check. Both rules walk the same
            # list and report the same count today; ``min`` keeps the denominator
            # honest if either ever grows a per-file skip of its own.
            scanned += min(catches_checked, unreachable_checked)

        catches = normalize_smell_matches(
            catch_entries,
            content_key="type",
            default_content="catch",
        )
        for match in catches:
            issues.append(make_issue(
                "smells", match.file, f"empty_catch::{match.line}",
                tier=3, confidence="high",
                summary=f"Empty {match.content} — swallows errors silently",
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
                "smells", match.file, f"unreachable_code::{match.line}",
                tier=3, confidence="high",
                summary=f"Unreachable code after {match.content}",
            ))
        if unreachable:
            log(f"         unreachable code: {len(unreachable)}")

        # The denominator is the population this phase actually parsed, never
        # the finding count: a potential equal to the number of findings pins
        # the pass rate at ``1 - mean(confidence weight)`` on every corpus, so
        # one dirty file and a hundred dirty files score identically. It is
        # keyed on the detector id the issues above carry (``smells``), not on
        # the ``empty_catch`` / ``unreachable_code`` rule names — a key no
        # detector reports is dropped by ``merge_potentials`` and leaves the
        # dimension without a denominator for ``_synthesize_denominators`` to
        # fabricate one and flag the scan degraded. ``scanned`` is that parsed
        # population because a file the parse cache refused is silent in both
        # rules, and charging it as a clean check is the same fabrication the
        # rule-name key was.
        population = adjust_potential(lang.zone_map, scanned)
        if population > 0:
            potentials["smells"] = population

        _record_parse_read_failures(lang)
        return issues, potentials

    return DetectorPhase("AST smells", run)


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

        groups = _group_files_by_spec(lang.file_finder(path), spec, spec_for_file)
        issues: list[Issue] = []
        potentials: dict[str, int] = {}

        entries: list[dict] = []
        scanned = 0
        for file_spec, files in groups:
            try:
                group_entries, checked = detect_responsibility_cohesion(files, file_spec)
            except GrammarUnavailable as error:
                _record_grammar_unavailable(
                    lang,
                    detector="responsibility_cohesion",
                    label="Responsibility cohesion",
                    error=error,
                )
                log(
                    "         responsibility cohesion skipped for "
                    f"{error.grammar}: {error.cause}"
                )
                continue
            entries.extend(group_entries)
            scanned += checked
        for e in entries:
            families = ", ".join(e["families"][:4])
            issues.append(make_issue(
                "responsibility_cohesion", e["file"],
                f"cohesion::{e['file']}",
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

        # The key already matched the detector, which is why this half of the
        # defect was silent: the *value* was the number of low-cohesion files,
        # so every corpus read as ``1 - mean(confidence weight)`` no matter how
        # many files were examined. ``checked`` is the analyzer's own count of
        # the files it parsed, which is the population this detector scored.
        population = adjust_potential(lang.zone_map, scanned)
        if population > 0:
            potentials["responsibility_cohesion"] = population

        _record_parse_read_failures(lang)
        return issues, potentials

    return DetectorPhase("Responsibility cohesion", run)


def make_unused_imports_phase(spec: TreeSitterLangSpec) -> DetectorPhase:
    """Create an unused imports phase."""

    def run(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        from amussis.languages._framework.treesitter.analysis.unused_imports import (
            detect_unused_imports,
        )

        file_list = lang.file_finder(path)
        issues: list[Issue] = []
        potentials: dict[str, int] = {}

        try:
            # ``checked`` is the analyzer's own parsed count, never
            # ``len(file_list)``. A language whose analyzer declines to run —
            # Dart, whose import usage needs library resolution — reports 0 for
            # a full file list, so the phase publishes no ``unused`` denominator
            # for it instead of a fabricated clean one, and a file the parse
            # cache could not read charges nothing either.
            entries, scanned = detect_unused_imports(file_list, spec, scan_path=path)
        except GrammarUnavailable as error:
            _record_grammar_unavailable(
                lang,
                detector="unused",
                label="Unused imports",
                error=error,
            )
            log(f"         unused imports skipped for {error.grammar}: {error.cause}")
            entries, scanned = [], 0
        for e in entries:
            symbol = e.get("symbol")
            issue_name = f"unused_import::{e['line']}" + (f"::{symbol}" if symbol else "")
            issues.append(make_issue(
                "unused", e["file"], issue_name,
                tier=3, confidence="medium",
                summary=f"Unused import: {e['name']}",
            ))
        if entries:
            log(f"         unused imports: {len(entries)}")

        # Same rule as the AST smells phase: the denominator is the parsed
        # population keyed on the detector id (``unused``), not the number of
        # unused imports keyed on the rule name (``unused_imports``). A file
        # with three unused imports and a file with one would otherwise charge
        # the same denominator as the whole project's finding count. Because
        # ``scanned`` is the analyzer's count, a language it declines leaves the
        # gate below shut: no ``unused`` potential at all, so
        # ``_synthesize_denominators`` can substitute the honest one instead of
        # trusting a fabricated clean population.
        population = adjust_potential(lang.zone_map, scanned)
        if population > 0:
            potentials["unused"] = population

        _record_parse_read_failures(lang)
        return issues, potentials

    return DetectorPhase("Unused imports", run)


# ── Convenience: all tree-sitter phases for a named language ──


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
