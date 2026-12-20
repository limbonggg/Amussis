"""Go detector phase runners.

Originally contributed by tinker495 (KyuSeok Jung) in PR #128.
"""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine.detectors.base import ComplexitySignal
from amussis.languages._framework.base.shared_phases import (
    run_coupling_phase,
    run_structural_phase,
)
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.state_io import Issue

GO_COMPLEXITY_SIGNALS = [
    ComplexitySignal(
        "if/else branches",
        r"\b(?:if|else\s+if|else)\b",
        weight=1,
        threshold=25,
    ),
    ComplexitySignal(
        "switch/case",
        r"\b(?:switch|case)\b",
        weight=1,
        threshold=10,
    ),
    ComplexitySignal(
        "select blocks",
        r"\bselect\b",
        weight=2,
        threshold=5,
    ),
    ComplexitySignal(
        "for loops",
        r"\bfor\b",
        weight=1,
        threshold=15,
    ),
    ComplexitySignal(
        "goroutines",
        r"\bgo\s+\w+",
        weight=2,
        threshold=5,
    ),
    ComplexitySignal(
        "defer",
        r"\bdefer\b",
        weight=1,
        threshold=10,
    ),
    ComplexitySignal(
        "TODOs",
        r"(?m)//\s*(?:TODO|FIXME|HACK|XXX)",
        weight=2,
        threshold=0,
    ),
]


def phase_structural(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run structural detectors (large/complexity/flat directories/god structs)."""
    from amussis.languages._framework.generic_support.structural import (
        god_rules_for,
        make_god_extractor,
    )
    from amussis.languages._framework.treesitter.specs.compiled import GO_SPEC

    god_rules = god_rules_for(GO_SPEC)
    god_extractor_fn = None
    if god_rules:
        god_extractor_fn = make_god_extractor(GO_SPEC, lang.file_finder, lang)
    return run_structural_phase(
        path,
        lang,
        complexity_signals=GO_COMPLEXITY_SIGNALS,
        log_fn=log,
        god_rules=god_rules,
        god_extractor_fn=god_extractor_fn,
    )


def phase_coupling(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run coupling-oriented detectors against the Go import graph."""
    from amussis.languages.go.detectors.deps import build_dep_graph

    return run_coupling_phase(
        path,
        lang,
        build_dep_graph_fn=build_dep_graph,
        log_fn=log,
    )
