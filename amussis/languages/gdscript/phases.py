"""GDScript detector phase runners."""

from __future__ import annotations

from amussis.base.output.terminal import log
from amussis.engine.detectors.base import ComplexitySignal
from amussis.languages._framework.base.plugin_phases import (
    make_coupling_phase,
    make_structural_phase,
)
from amussis.languages.gdscript.detectors.deps import (
    build_dep_graph,
    find_gdscript_dynamic_imports,
)

GDSCRIPT_COMPLEXITY_SIGNALS = [
    ComplexitySignal("funcs", r"(?m)^\s*func\s+\w+\s*\(", weight=1, threshold=20),
    ComplexitySignal(
        "control flow",
        r"\b(?:if|elif|else|match|for|while)\b",
        weight=1,
        threshold=25,
    ),
    ComplexitySignal(
        "signals",
        r"(?m)^\s*signal\s+[A-Za-z_]\w*",
        weight=1,
        threshold=12,
    ),
    ComplexitySignal(
        "TODOs",
        r"(?m)#\s*(?:TODO|FIXME|HACK|XXX)",
        weight=2,
        threshold=0,
    ),
]


phase_structural = make_structural_phase(
    complexity_signals=GDSCRIPT_COMPLEXITY_SIGNALS,
    log_fn=log,
)

phase_coupling = make_coupling_phase(
    build_dep_graph_fn=build_dep_graph,
    log_fn=log,
    dynamic_import_finder=find_gdscript_dynamic_imports,
)
