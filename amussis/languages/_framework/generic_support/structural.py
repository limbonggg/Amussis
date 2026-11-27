"""Structural/coupling phase builders for generic language plugins."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from amussis.base.exception_sets import GrammarUnavailable
from amussis.base.optional_deps import TREESITTER_EXTRAS_HINT
from amussis.languages._framework.base.types import DetectorPhase

if TYPE_CHECKING:
    from amussis.languages._framework.base.types import LangRuntimeContract
    from amussis.languages._framework.treesitter import TreeSitterLangSpec
    from amussis.state_io import Issue


logger = logging.getLogger(__name__)

# The god-class record shares the registered ``structural`` detector id (the
# File health scoring key) with the complexity record in
# ``shared_phases_structural``, so the two merge into one ``detector_coverage``
# entry. Its identity is therefore this reason, and its impact text names only
# the findings it lost.
_GOD_CLASS_GRAMMAR_UNAVAILABLE_REASON = "grammar_unavailable_god_class_extraction"


def _make_structural_phase(
    treesitter_spec: TreeSitterLangSpec | None = None,
) -> DetectorPhase:
    """Create a structural analysis phase for generic plugins."""
    from amussis.base.output.terminal import log
    from amussis.engine.detectors.base import ComplexitySignal

    signals = [
        ComplexitySignal(
            "TODOs",
            r"(?://|#|--|/\*)\s*(?:TODO|FIXME|HACK|XXX)",
            weight=2,
            threshold=0,
        ),
    ]

    if treesitter_spec is not None:
        from amussis.languages._framework.treesitter import is_available

        if is_available():
            from amussis.languages._framework.treesitter.analysis.complexity_function_metrics import (
                make_cyclomatic_complexity_compute,
                make_long_functions_compute,
                make_max_params_compute,
            )
            from amussis.languages._framework.treesitter.analysis.complexity_nesting import (
                make_callback_depth_compute,
                make_nesting_depth_compute,
            )

            signals.append(
                ComplexitySignal(
                    "nesting_depth",
                    None,
                    weight=3,
                    threshold=4,
                    compute=make_nesting_depth_compute(treesitter_spec),
                )
            )
            signals.append(
                ComplexitySignal(
                    "long_functions",
                    None,
                    weight=3,
                    threshold=80,
                    compute=make_long_functions_compute(treesitter_spec),
                )
            )
            signals.append(
                ComplexitySignal(
                    "cyclomatic_complexity",
                    None,
                    weight=2,
                    threshold=15,
                    compute=make_cyclomatic_complexity_compute(treesitter_spec),
                )
            )
            signals.append(
                ComplexitySignal(
                    "many_params",
                    None,
                    weight=2,
                    threshold=7,
                    compute=make_max_params_compute(treesitter_spec),
                )
            )
            signals.append(
                ComplexitySignal(
                    "callback_depth",
                    None,
                    weight=2,
                    threshold=3,
                    compute=make_callback_depth_compute(treesitter_spec),
                )
            )

    god_rules = None
    has_class_query = treesitter_spec is not None and treesitter_spec.class_query
    if has_class_query:
        from amussis.engine.detectors.base import GodRule

        god_rules = [
            GodRule("methods", "methods", lambda c: len(c.methods), 15),
            GodRule("loc", "LOC", lambda c: c.loc, 500),
            GodRule("attributes", "attributes", lambda c: len(c.attributes), 10),
        ]

    def run(
        path: Path,
        lang: LangRuntimeContract,
    ) -> tuple[list[Issue], dict[str, int]]:
        from amussis.languages._framework.base.shared_phases import (
            run_structural_phase,
        )

        god_extractor_fn = None
        if god_rules and has_class_query:
            god_extractor_fn = _make_god_extractor(treesitter_spec, lang.file_finder, lang)

        return run_structural_phase(
            path,
            lang,
            complexity_signals=signals,
            log_fn=log,
            min_loc=40,
            god_rules=god_rules,
            god_extractor_fn=god_extractor_fn,
        )

    return DetectorPhase(
        "Structural analysis", run, detector_ids=("structural", "flat_dirs")
    )


def _make_god_extractor(treesitter_spec, file_finder, lang):
    """Create a god-class extractor function bound to the given spec."""

    def extractor(path: Path):
        return _extract_ts_classes(path, treesitter_spec, file_finder, lang)

    return extractor


def _extract_ts_classes(path, treesitter_spec, file_finder, lang=None):
    """Extract classes with methods populated via tree-sitter.

    Returns [] for the two degraded-host cases: ``ImportError`` (the pack is
    absent, so there is nothing to parse) and ``GrammarUnavailable`` (a grammar
    the pack does not ship, or a binding that fails to load). The latter is a
    real loss -- god-class findings silently disappearing would read as "no god
    classes" -- so it is recorded as reduced coverage for the structural
    detector and logged. Every other error propagates: it is a bug, not a
    degraded host, and swallowing it is what turned a broken grammar into a
    wrong answer.
    """
    try:
        from collections import defaultdict

        from amussis.languages._framework.treesitter.analysis.extractors import (
            ts_extract_classes,
            ts_extract_functions,
        )

        file_list = file_finder(path)
        classes = ts_extract_classes(path, treesitter_spec, file_list)
        if not classes:
            return classes

        functions = ts_extract_functions(path, treesitter_spec, file_list)
        by_file = defaultdict(list)
        for function in functions:
            by_file[function.file].append(function)
        for cls in classes:
            cls_end = cls.line + cls.loc
            for function in by_file.get(cls.file, []):
                if cls.line <= function.line <= cls_end:
                    cls.methods.append(function)

        return classes
    except ImportError as exc:
        # The tree-sitter package itself is absent: the plugin's structural
        # phase still has its non-tree-sitter signals, so degrade quietly.
        logger.debug("tree-sitter class extraction unavailable: %s", exc)
        return []
    except GrammarUnavailable as error:
        # A grammar the pack does not ship, or a binding that fails to load:
        # a genuine parse-init failure. Record it (when a runtime is available)
        # and degrade loudly; anything else propagates, because a ValueError or
        # RuntimeError inside extraction is a bug, not a degraded host.
        if lang is not None:
            from amussis.languages._framework.base.shared_phases_helpers import (
                _record_detector_coverage,
            )
            from amussis.languages._framework.base.shared_phases_structural import (
                STRUCTURAL_COVERAGE_DETECTOR,
            )
            from amussis.languages._framework.base.types import DetectorCoverageStatus

            grammar = str(error.grammar)
            cause = f" ({error.cause})" if error.cause is not None else ""
            record = DetectorCoverageStatus(
                detector=STRUCTURAL_COVERAGE_DETECTOR,
                status="reduced",
                confidence=0.0,
                summary=(
                    f"Structural analysis: god-class extraction did not run for "
                    f"the '{grammar}' grammar{cause}."
                ),
                impact=(
                    "god-class findings are missing for this scan, so an absence "
                    "of god classes is not evidence that the codebase has none."
                ),
                remediation=(
                    f"Install a tree-sitter build that ships the {grammar} grammar "
                    f"({TREESITTER_EXTRAS_HINT}) and rerun scan."
                ),
                reason=_GOD_CLASS_GRAMMAR_UNAVAILABLE_REASON,
            )
            _record_detector_coverage(lang, record)
            logger.warning(
                "tree-sitter class extraction skipped for %s: %s",
                grammar,
                error.cause,
            )
        return []


def _make_coupling_phase(
    dep_graph_fn: Callable[[Path], dict[str, dict[str, object]]],
) -> DetectorPhase:
    """Create a coupling phase for generic plugins with a dep graph."""
    from amussis.base.output.terminal import log

    def run(
        path: Path,
        lang: LangRuntimeContract,
    ) -> tuple[list[Issue], dict[str, int]]:
        from amussis.languages._framework.base.shared_phases import (
            run_coupling_phase,
        )

        return run_coupling_phase(
            path,
            lang,
            build_dep_graph_fn=dep_graph_fn,
            log_fn=log,
        )

    return DetectorPhase(
        "Coupling + cycles + orphaned",
        run,
        detector_ids=("single_use", "cycles", "orphaned"),
    )


__all__ = ["_make_coupling_phase", "_make_structural_phase"]
