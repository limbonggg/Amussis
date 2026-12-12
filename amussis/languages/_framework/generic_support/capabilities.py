"""Capability and stub helpers for generic language plugins."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.base.optional_deps import TREESITTER_EXTRAS_HINT
from amussis.engine.contracts.zones import COMMON_ZONE_RULES, Zone, ZoneRule
from amussis.languages._framework.base import phase_registry
from amussis.languages._framework.base.types import DetectorCoverageStatus, LangConfig


_PROBE_ATTEMPTS = 0


def _probe_treesitter_extras() -> tuple[bool, str | None] | None:
    """Real import probe, once; ``None`` only when even that recorded nothing.

    ``treesitter_extras_state()`` probes on a miss once the package registered
    its probe; when it did not, import the package here (its ``__init__`` runs
    the same real import) so a not-yet-imported host answers from an attempt
    instead of defaulting unknown to absent. One attempt per process.
    """
    state = phase_registry.treesitter_extras_state()
    global _PROBE_ATTEMPTS
    if state is None and _PROBE_ATTEMPTS == 0:
        _PROBE_ATTEMPTS += 1
        try:
            import amussis.languages._framework.treesitter as _ts  # noqa: F401
        except Exception:  # pragma: no cover - degraded host; stays unknown
            pass
        state = phase_registry.treesitter_extras_state()
    return state


def has_tree_sitter_language_pack() -> bool:
    """Return True when the tree-sitter extras are installed *and* importable.

    This is the reporting half of the one availability predicate. It reads the
    state the tree-sitter package pushed to ``base.phase_registry`` after its
    real import attempt -- the same answer ``treesitter.is_available()`` gives
    plugin construction, so the two cannot disagree.

    ``find_spec`` is not a substitute: a module can be findable and still fail
    to import (a half-installed native dependency does exactly that), and such
    a host must not be told to install what it already has. This read probes
    the real import first (see :func:`_probe_treesitter_extras`), so a report
    before any tree-sitter import still answers from a real attempt; the
    synthesizers treat a still-unknown answer as "do not synthesize".
    """
    state = _probe_treesitter_extras()
    return bool(state[0]) if state is not None else False


def _treesitter_unknown() -> bool:
    """True when no real import attempt has recorded an answer yet."""
    return _probe_treesitter_extras() is None


SHARED_PHASE_LABELS = frozenset(
    {
        "Security",
        "Subjective review",
        "Boilerplate duplication",
        "Duplicates",
        "Structural analysis",
        "Coupling + cycles + orphaned",
        "Test coverage",
        "AST smells",
        "Responsibility cohesion",
        "Unused imports",
        "Signature analysis",
    }
)


def make_file_finder(
    extensions: list[str], exclusions: list[str] | None = None
) -> Callable:
    """Return a file finder function for the given extensions."""
    excl = exclusions or []

    def finder(path: str | Path) -> list[str]:
        return find_source_files(
            path,
            extensions,
            SourceDiscoveryOptions(exclusions=tuple(excl or [])),
        )

    return finder


def empty_dep_graph(path: Path) -> dict[str, dict[str, Any]]:
    """Stub dep graph builder — generic plugins have no import parsing."""
    del path
    return {}


def noop_extract_functions(path: Path) -> list[Any]:
    """Stub function extractor — generic plugins don't extract functions."""
    del path
    return []


def generic_zone_rules(extensions: list[str]) -> list[ZoneRule]:
    """Minimal zone rules: test dirs -> test, vendor/node_modules -> vendor, plus common."""
    del extensions
    return [ZoneRule(Zone.VENDOR, ["/node_modules/"])] + COMMON_ZONE_RULES


AST_SMELLS_LABEL = "AST smells"
COHESION_LABEL = "Responsibility cohesion"
UNUSED_IMPORTS_LABEL = "Unused imports"
TREESITTER_PHASE_LABELS = frozenset({AST_SMELLS_LABEL, COHESION_LABEL, UNUSED_IMPORTS_LABEL})
COMPLEXITY_SIGNALS_LABEL = "tree-sitter complexity signals"
EXTRACTION_FALLBACK_LABEL = "tree-sitter function extraction (regex fallback)"


@dataclass(frozen=True)
class TreesitterDeclaration:
    """What a plugin would register if the tree-sitter extras imported.

    Declared by the plugin itself so the answer never depends on whether
    ``tree_sitter_language_pack`` happens to be importable on this host.
    """

    phases: tuple[str, ...] = ()
    complexity_signals: bool = False
    extraction_fallback: bool = False


_SPEC_OWNERS: dict[str, tuple[Any, ...]] = {}

_TOOL_LABELS: dict[str, tuple[str, ...]] = {}


def _registration_key(lang: object) -> str:
    return str(lang or "").strip().lower()


def record_spec_ownership(lang: str, spec: Any) -> None:
    """Record that ``lang``'s tree-sitter surface comes from ``spec``.

    Called by ``generic_lang`` for the spec it was handed, whether or not the
    extras are importable on this host: the capability report exists precisely
    to say what a bare host lost, so the record must not depend on the pack.
    An explicit ``spec=None`` opt-out is recorded as the empty tuple, so a
    plugin that refused a spec is never resurrected by the name-keyed fallback
    if the registry later gains a spec for that name.
    """
    key = _registration_key(lang)
    if key:
        _SPEC_OWNERS[key] = () if spec is None else (spec,)


def record_tool_labels(lang: str, labels: Iterable[str]) -> None:
    """Record the phase labels ``lang`` built from its external-tool specs."""
    key = _registration_key(lang)
    if key:
        _TOOL_LABELS[key] = tuple(str(label) for label in labels)


def tool_phase_labels(cfg: Any) -> tuple[str, ...] | None:
    """Ordered external-tool phase labels for ``cfg``.

    ``None`` means the plugin never declared a tool table (a full plugin or a
    hand-built config): callers must not infer tools from phase labels, which
    is the mislabelling this function removes.
    """
    recorded = _TOOL_LABELS.get(
        _registration_key(getattr(cfg, "name", "") or "")
    )
    if recorded is None:
        return None
    present = {getattr(phase, "label", "") for phase in getattr(cfg, "phases", ()) or ()}
    return tuple(label for label in recorded if label in present)


_DECLARATIONS: dict[str, TreesitterDeclaration] = {}


def declare_treesitter(
    lang: str,
    *,
    phases: Iterable[str] = (),
    specs: Iterable[Any] = (),
    exclude: Iterable[str] = (),
    complexity_signals: bool = False,
    extraction_fallback: bool = False,
) -> None:
    """Record what ``lang`` would register if the tree-sitter extras imported.

    Only plugins that cherry-pick from the shared phase set need to call this —
    a plugin whose phases come verbatim from ``all_treesitter_phases`` is
    derived from its spec instead (see ``_expected_treesitter_capability``).
    Declaring an empty phase tuple is a valid opt-out meaning "this plugin has
    no tree-sitter surface to lose".

    ``specs`` declares by identity rather than by phase-name list: pass the
    spec objects the plugin borrows (C/C++ reuses ``C_SPEC``/``CPP_SPEC``
    across two grammars, so there is no single spec registered under "cxx" for
    a name-keyed lookup to find) and the labels are derived with
    ``treesitter_phase_labels_for_spec``, which cannot drift from the label
    rule the publisher uses. ``exclude`` drops labels the plugin deliberately
    does not register (cxx builds only the AST-smells and cohesion factories,
    so unused-imports is excluded). ``phases`` and ``specs`` are alternatives
    — passing both raises ``ValueError``.

    ``extraction_fallback`` marks a plugin whose function extractor keeps
    working on a regex path when the extras are absent. That degradation is
    real but invisible: the phase still runs, it just sees less.
    """
    key = str(lang or "").strip().lower()
    if not key:
        return
    declared = [str(label) for label in phases]
    borrowed = [spec for spec in specs if spec is not None]
    if declared and borrowed:
        raise ValueError(
            "declare_treesitter: pass either phases= or specs=, not both"
        )
    if borrowed:
        excluded = {str(label) for label in exclude}
        ordered: list[str] = []
        for spec in borrowed:
            for label in treesitter_phase_labels_for_spec(spec, exclude=excluded):
                if label not in ordered:
                    ordered.append(label)
        declared = ordered
    _DECLARATIONS[key] = TreesitterDeclaration(
        phases=tuple(declared),
        complexity_signals=bool(complexity_signals),
        extraction_fallback=bool(extraction_fallback),
    )


def treesitter_declaration(lang: str) -> TreesitterDeclaration | None:
    """Return the plugin's own declaration, or None when it relies on its spec."""
    return _DECLARATIONS.get(str(lang or "").strip().lower())


def treesitter_phase_contract() -> dict[str, tuple[str, ...]]:
    """Return ``{language: phases it expects to register}`` for declared plugins."""
    return {
        name: declaration.phases
        for name, declaration in _DECLARATIONS.items()
        if declaration.phases
    }


def treesitter_phase_labels_for_spec(
    spec: Any,
    *,
    exclude: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return the labels the shared factories register for ``spec``.

    Mirrors ``all_treesitter_phases``: no function query means no phases at all,
    and unused imports only exist when the spec can resolve imports.

    ``publish_spec_phases`` encodes the same rule against the spec objects it
    owns. The two cannot share code -- ``treesitter`` may not import this
    module, or the pair forms the cross-layer cycle ``phase_registry`` exists
    to break -- so a drift guard in the tests compares both answers for every
    spec.
    """
    if spec is None or not getattr(spec, "function_query", None):
        return ()
    labels = [AST_SMELLS_LABEL, COHESION_LABEL]
    if getattr(spec, "import_query", None):
        labels.append(UNUSED_IMPORTS_LABEL)
    excluded = {str(label) for label in exclude}
    return tuple(label for label in labels if label not in excluded)


def registered_spec_phase_labels(spec_name: str) -> tuple[str, ...] | None:
    """Phase labels for a spec name, or None when nothing registered it.

    Backed by :mod:`languages._framework.base.phase_registry`, a neutral module
    both this layer and the tree-sitter package import. Reading the registry
    directly (rather than asking ``treesitter``) keeps this module out of a
    cross-layer cycle. The registry owns the miss: it calls the publisher the
    tree-sitter package registers when it is imported, so a reader that arrives
    first still gets the specs. Without that push the "Not available" report
    would go silent on exactly the host that needs it.
    """
    return phase_registry.registered_spec_phase_labels(spec_name)


def treesitter_phase_labels(
    spec_name: str,
    *,
    exclude: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return the shared phase labels for a registered spec name.

    Falls back to an empty tuple when the spec is unknown (tree-sitter extras
    absent, or the name is not a registered spec), which is the honest answer:
    this layer cannot know without asking the registry owner.
    """
    phases = registered_spec_phase_labels(spec_name)
    if phases is None:
        return ()
    dropped = {str(x) for x in exclude}
    return tuple(p for p in phases if p not in dropped)


def _expected_treesitter_capability(cfg: Any) -> TreesitterDeclaration:
    """Resolve what ``cfg`` registers whenever the extras import.

    The plugin's own declaration wins; otherwise the answer is derived from
    the spec *objects* the plugin borrows, recorded at construction — never
    from ``cfg.name``, which is a key only in the plugin's own namespace. A
    plugin named ``myrust`` borrowing ``RUST_SPEC`` has nothing registered
    under "myrust", so a name-keyed lookup reported it as fully provisioned
    while it lost every phase. The spec-name lookup below survives for
    plugins whose spec is registered under their own name.
    """
    name = str(getattr(cfg, "name", "") or "").strip().lower()
    if not name:
        return TreesitterDeclaration()

    declared = treesitter_declaration(name)
    if declared is not None:
        return declared

    if name in _SPEC_OWNERS:
        owned = _SPEC_OWNERS[name]
        if not owned:
            return TreesitterDeclaration()
        labels: list[str] = []
        for spec in owned:
            for label in treesitter_phase_labels_for_spec(spec):
                if label not in labels:
                    labels.append(label)
        return TreesitterDeclaration(
            phases=tuple(labels),
            complexity_signals=getattr(cfg, "integration_depth", "full") != "full",
        )

    phases = registered_spec_phase_labels(name)
    if not phases:
        return TreesitterDeclaration()
    return TreesitterDeclaration(
        phases=phases,
        complexity_signals=getattr(cfg, "integration_depth", "full") != "full",
    )


def _extras_missing_hint() -> str:
    """Name the extras and what to do, distinguishing absent from broken.

    A pack that is installed but unimportable must not be described as one the
    user has yet to install: the plain install hint is wrong on exactly the
    host that is hardest to diagnose.
    """
    state = phase_registry.treesitter_extras_state()
    detail = state[1] if state is not None else None
    if detail:
        return (
            f"tree-sitter extras (installed but unusable: {detail}; "
            f"reinstall with {TREESITTER_EXTRAS_HINT})"
        )
    return f"tree-sitter extras ({TREESITTER_EXTRAS_HINT})"


def _missing_optional_phases(cfg: Any) -> list[str]:
    """Return declared tree-sitter capabilities the runtime cannot execute."""
    expected = _expected_treesitter_capability(cfg)
    if not (
        expected.phases
        or expected.complexity_signals
        or expected.extraction_fallback
    ):
        return []

    present = {phase.label for phase in getattr(cfg, "phases", ()) or ()}
    missing = [label for label in expected.phases if label not in present]

    # Unknown (never probed) is not absent: do not synthesize the
    # extras-absent losses below from a missing answer.
    extras_absent = not has_tree_sitter_language_pack() and not _treesitter_unknown()
    if extras_absent and expected.complexity_signals:
        missing.append(COMPLEXITY_SIGNALS_LABEL)
    if extras_absent and expected.extraction_fallback:
        missing.append(EXTRACTION_FALLBACK_LABEL)
    if missing and extras_absent:
        missing.append(_extras_missing_hint())
    return missing


TREESITTER_EXTRAS_UNAVAILABLE_REASON = "treesitter_extras_unavailable"
TREESITTER_EXTRAS_FALLBACK_REASON = "treesitter_extras_regex_fallback"

# Declared phase label -> (registered detector id, confidence). The detector
# ids are the ones the phase factories register (``DetectorPhase.detector_ids``
# in ``treesitter/phases.py``): ``apply_scan_coverage_to_dimension_scores``
# annotates a dimension only when its ``detectors`` mapping contains the id,
# so prose labels here would warn without marking anything reduced. Absent
# phases score 0.0 -- none of the detector contributed. The complexity-signal
# and extraction-fallback surfaces still run in degraded form (regex signals,
# regex extraction), so they carry the partial confidence the read-failure
# record uses instead of claiming a total loss.
_TREESITTER_PHASE_COVERAGE: dict[str, tuple[str, float]] = {
    AST_SMELLS_LABEL: ("smells", 0.0),
    COHESION_LABEL: ("responsibility_cohesion", 0.0),
    UNUSED_IMPORTS_LABEL: ("unused", 0.0),
}
_COMPLEXITY_SIGNALS_COVERAGE = ("structural", 0.5)
_EXTRACTION_FALLBACK_COVERAGE = ("signature", 0.5)


def _extras_remediation() -> str:
    """Name the install or reinstall step for an absent/unusable pack."""
    state = phase_registry.treesitter_extras_state()
    detail = state[1] if state is not None else None
    if detail:
        return (
            f"Reinstall the tree-sitter extras ({TREESITTER_EXTRAS_HINT}); "
            f"the current install is unusable: {detail}."
        )
    return f"Install the tree-sitter extras ({TREESITTER_EXTRAS_HINT}) and rerun scan."


def treesitter_extras_coverage_records(cfg: Any) -> list[DetectorCoverageStatus]:
    """Synthesize reduced-coverage records for tree-sitter losses.

    When the extras are absent the tree-sitter phases are never *registered*
    (``all_treesitter_phases`` returns ``[]``, generic plugins build without
    them, cherry-picking plugins return ``[]``), so no phase ever runs to
    record the loss the way ``_record_grammar_unavailable`` does for a missing
    grammar under an installed pack. The capability report printed that loss
    to stderr while the persisted ``scan_coverage`` stayed ``full``/1.0 --
    the clean result of detectors that never ran, read as evidence of clean
    code. This helper is the recording twin of
    :func:`_missing_optional_phases`: same expected surface, same present
    labels, rendered as coverage records the scan seeder persists.

    ``cfg`` may be a ``LangConfig`` or the ``LangRun`` facade over one; both
    forward ``name``/``phases``/``integration_depth``. Returns ``[]`` when the
    pack is installed (per-phase grammar records own that failure mode) or
    when nothing the plugin declared is missing.
    """
    if has_tree_sitter_language_pack() or _treesitter_unknown():
        return []

    expected = _expected_treesitter_capability(cfg)
    present = {phase.label for phase in getattr(cfg, "phases", ()) or ()}
    remediation = _extras_remediation()
    records: list[DetectorCoverageStatus] = []

    def reduced(coverage, summary, impact, reason):
        detector, confidence = coverage
        return DetectorCoverageStatus(
            detector=detector, status="reduced", confidence=confidence,
            summary=summary, impact=impact, remediation=remediation, reason=reason,
        )

    for label in expected.phases:
        coverage = _TREESITTER_PHASE_COVERAGE.get(label)
        if coverage is None or label in present:
            continue
        records.append(reduced(
            coverage,
            f"{label} did not run: the tree-sitter extras are not "
            "installed, so its phase was never registered.",
            f"{label} findings are missing from this scan; their clean "
            "result is not evidence of clean code.",
            TREESITTER_EXTRAS_UNAVAILABLE_REASON,
        ))
    if expected.complexity_signals:
        records.append(reduced(
            _COMPLEXITY_SIGNALS_COVERAGE,
            "Tree-sitter complexity signals did not run: the tree-sitter "
            "extras are not installed, so structural analysis used its "
            "regex signals only.",
            "Nesting depth, long-function, cyclomatic-complexity, "
            "parameter-count and callback-depth findings are missing "
            "from this scan.",
            TREESITTER_EXTRAS_FALLBACK_REASON,
        ))
    if expected.extraction_fallback:
        records.append(reduced(
            _EXTRACTION_FALLBACK_COVERAGE,
            "Function extraction ran on the regex fallback: the "
            "tree-sitter extras are not installed, so declarations "
            "were recovered without a grammar.",
            "Signature and structural conclusions rest on regex-extracted "
            "declarations, which miss call- and nesting-shaped "
            "declarations a grammar resolves.",
            TREESITTER_EXTRAS_FALLBACK_REASON,
        ))
    return records


def capability_report(cfg: LangConfig) -> tuple[list[str], list[str]] | None:
    """Return (present, missing) capability lists, or None when nothing is missing.

    Full-depth plugins return a report only when an optional dependency is
    missing, so a provisioned host keeps printing nothing extra.
    """
    optional_missing = _missing_optional_phases(cfg)
    if not optional_missing:
        try:
            from amussis.languages._framework import treesitter as _ts

            _ts.publish_spec_phases()
        except ImportError:  # pragma: no cover - layer cycle guard
            pass
        optional_missing = _missing_optional_phases(cfg)

    if cfg.integration_depth == "full":
        return ([], optional_missing) if optional_missing else None

    phase_labels = {p.label for p in cfg.phases}
    present: list[str] = []
    missing: list[str] = []

    def check(condition: bool, label: str) -> None:
        (present if condition else missing).append(label)

    tool_labels = tool_phase_labels(cfg)
    if tool_labels is None:
        tool_labels = tuple(
            p.label for p in cfg.phases if p.label not in SHARED_PHASE_LABELS
        )
    check(
        bool(tool_labels),
        f"linting ({', '.join(tool_labels)})" if tool_labels else "linting",
    )
    custom_labels = [
        p.label
        for p in cfg.phases
        if p.label not in SHARED_PHASE_LABELS and p.label not in tool_labels
    ]
    if custom_labels:
        present.append(f"custom detectors ({', '.join(custom_labels)})")
    check(bool(cfg.fixers), "auto-fix")
    check(cfg.build_dep_graph is not empty_dep_graph, "import analysis")
    check(cfg.extract_functions is not noop_extract_functions, "function extraction")
    check("Security" in phase_labels, "security scan")
    check("Boilerplate duplication" in phase_labels, "boilerplate detection")
    check("Subjective review" in phase_labels, "design review")
    missing.extend(optional_missing)

    return present, missing


__all__ = [
    "AST_SMELLS_LABEL",
    "COHESION_LABEL",
    "COMPLEXITY_SIGNALS_LABEL",
    "EXTRACTION_FALLBACK_LABEL",
    "SHARED_PHASE_LABELS",
    "TREESITTER_EXTRAS_HINT",
    "TREESITTER_PHASE_LABELS",
    "UNUSED_IMPORTS_LABEL",
    "TREESITTER_EXTRAS_FALLBACK_REASON",
    "TREESITTER_EXTRAS_UNAVAILABLE_REASON",
    "TreesitterDeclaration",
    "capability_report",
    "declare_treesitter",
    "empty_dep_graph",
    "generic_zone_rules",
    "make_file_finder",
    "noop_extract_functions",
    "treesitter_declaration",
    "treesitter_extras_coverage_records",
    "treesitter_phase_contract",
    "treesitter_phase_labels",
    "treesitter_phase_labels_for_spec",
    "record_spec_ownership",
    "record_tool_labels",
    "tool_phase_labels",
]
