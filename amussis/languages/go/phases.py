"""Go detector phase runners.

Originally contributed by tinker495 (KyuSeok Jung) in PR #128.
"""

from __future__ import annotations

from amussis.base.output.terminal import log
from amussis.engine.detectors.base import ComplexitySignal
from amussis.languages._framework.base.shared_phases import (
    make_structural_coupling_phase_pair,
)
from amussis.languages.go.detectors.deps import build_dep_graph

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


phase_structural, phase_coupling = make_structural_coupling_phase_pair(
    complexity_signals=GO_COMPLEXITY_SIGNALS,
    build_dep_graph_fn=build_dep_graph,
    log_fn=log,
)
