"""Dart detector phase runners."""

from __future__ import annotations

from amussis.base.output.terminal import log
from amussis.engine.detectors.base import ComplexitySignal
from amussis.languages._framework.base.shared_phases import (
    make_structural_coupling_phase_pair,
)
from amussis.languages.dart.detectors.deps import build_dep_graph

DART_COMPLEXITY_SIGNALS = [
    ComplexitySignal(
        "imports",
        r"(?m)^\s*(?:import|export|part)\s+['\"]",
        weight=1,
        threshold=20,
    ),
    ComplexitySignal(
        "TODOs",
        r"(?m)//\s*(?:TODO|FIXME|HACK|XXX)",
        weight=2,
        threshold=0,
    ),
    ComplexitySignal(
        "control flow",
        r"\b(?:if|else\s+if|switch|for|while|catch)\b",
        weight=1,
        threshold=25,
    ),
    ComplexitySignal(
        "classes",
        r"(?m)^\s*(?:abstract\s+)?class\s+\w+",
        weight=2,
        threshold=5,
    ),
]


phase_structural, phase_coupling = make_structural_coupling_phase_pair(
    complexity_signals=DART_COMPLEXITY_SIGNALS,
    build_dep_graph_fn=build_dep_graph,
    log_fn=log,
)
