"""GDScript detector phase runners."""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import Issue
from amussis.engine.detectors.base import ComplexitySignal
from amussis.languages._framework.base.shared_phases import (
    run_coupling_phase,
    run_structural_phase,
)
from amussis.languages._framework.base.types import LangRuntimeContract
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


def phase_structural(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run structural detectors (large/complexity/flat directories)."""
    return run_structural_phase(
        path,
        lang,
        complexity_signals=GDSCRIPT_COMPLEXITY_SIGNALS,
        log_fn=log,
    )


def phase_coupling(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run coupling-oriented detectors against GDScript references."""
    return run_coupling_phase(
        path,
        lang,
        build_dep_graph_fn=build_dep_graph,
        log_fn=log,
        dynamic_import_finder=find_gdscript_dynamic_imports,
    )
