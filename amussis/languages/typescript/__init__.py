"""TypeScript/React language configuration for amussis."""

from __future__ import annotations

from pathlib import Path

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.discovery.paths import get_area
from amussis.base.discovery.source import find_sql_files
from amussis.engine.contracts.zones import FileZoneMap, ZoneRule
from amussis.languages._framework.base.phase_builders import (
    detector_phase_security,
    detector_phase_signature,
    detector_phase_test_coverage,
    shared_subjective_duplicates_tail,
)
from amussis.languages._framework.base.shared_phases_helpers import (
    _entries_to_issues,
    _log_phase_summary,
)
from amussis.languages._framework.base.types import (
    BoundaryRule,
    DetectorEntry,
    DetectorPhase,
    LangConfig,
    LangRuntimeContract,
    LangSecurityResult,
)
from amussis.languages._framework.frameworks.phases import framework_phases
from amussis.languages._framework.generic_support.capabilities import (
    COHESION_LABEL,
    declare_treesitter,
)
from amussis.languages._framework.registry.registration import register_full_plugin
from amussis.languages._framework.registry.state import register_lang_hooks
from amussis.languages.typescript import test_coverage as ts_test_coverage_hooks
from amussis.languages.typescript._fixers import get_ts_fixers
import amussis.languages.typescript.commands as ts_commands_mod
import amussis.languages.typescript.detectors.deps as deps_detector_mod
from amussis.languages.typescript.detectors.security.detector import detect_ts_security
from amussis.languages.typescript.extractors_functions import extract_ts_functions
from amussis.languages.typescript.phases_basic import (
    phase_deprecated,
    phase_exports,
    phase_logs,
    phase_unused,
)
from amussis.languages.typescript.phases_coupling import phase_coupling
from amussis.languages.typescript.phases_smells import phase_smells
from amussis.languages.typescript.phases_structural import phase_structural
from amussis.languages.typescript.detectors.io import iter_typescript_sources
from amussis.languages.typescript.review import (
    HOLISTIC_REVIEW_DIMENSIONS as TS_HOLISTIC_REVIEW_DIMENSIONS,
    MIGRATION_MIXED_EXTENSIONS as TS_MIGRATION_MIXED_EXTENSIONS,
    MIGRATION_PATTERN_PAIRS as TS_MIGRATION_PATTERN_PAIRS,
    REVIEW_GUIDANCE as TS_REVIEW_GUIDANCE,
    api_surface as ts_review_api_surface,
    module_patterns as ts_review_module_patterns,
)
from amussis.languages.typescript._zones import TS_ZONE_RULES
from amussis.languages.typescript.plugin_contract import (
    TS_BARREL_NAMES,
    TS_COMPLEXITY_THRESHOLD,
    TS_DEFAULT_SRC,
    TS_ENTRY_PATTERNS,
    TS_EXCLUSIONS,
    TS_EXTENSIONS,
    TS_LARGE_THRESHOLD,
)


def _ts_treesitter_phases() -> list[DetectorPhase]:
    """Cherry-pick tree-sitter phases that complement TS's own detectors."""
    from amussis.languages._framework.treesitter import get_spec, is_available
    from amussis.languages._framework.treesitter.phases import make_cohesion_phase

    if not is_available():
        return []

    spec = get_spec("typescript")
    if spec is None:
        return []

    return [make_cohesion_phase(spec)]


# TypeScript takes cohesion only — AST smells and unused imports would duplicate
# its own detectors. Declared without consulting availability so a host that
# lacks the extras still reports the phase it lost.
# TypeScript ships a cohesion detector of its own and picks its tree-sitter
# phases explicitly, so it declares them rather than inheriting the registry's.
# The old form asked the registry at import time, which is empty until the
# tree-sitter package has been imported -- so on a degraded host the plugin
# declared nothing and capability_report went silent. Declaring the label
# unconditionally is what makes the loss reportable.
declare_treesitter("typescript", phases=(COHESION_LABEL,))


def _ts_extract_functions(path):
    """Extract all TS functions for duplicate detection."""
    from amussis.base.discovery.source import find_ts_and_tsx_files

    functions = []
    for filepath in find_ts_and_tsx_files(path):
        if "node_modules" in filepath or ".d.ts" in filepath:
            continue
        functions.extend(extract_ts_functions(filepath))
    return functions


def _sql_zone_rules(zone_rules: list[ZoneRule]) -> list[ZoneRule]:
    """Return the language's zone rules with the ``/migrations/`` marker dropped.

    ``/migrations/`` is GENERATED for Django's machine-written Python
    migrations. A ``.sql`` migration is the opposite: hand-written schema code
    that production actually runs, and the canonical home of the
    ``CREATE VIEW`` this phase checks. Keeping that pattern would classify
    ``supabase/migrations/0001_init.sql`` GENERATED, and
    ``ZONE_POLICIES[GENERATED].skip_detectors`` is ``SKIP_ALL_DETECTORS`` --
    the finding would be dropped by the same gate that drops it under a
    widened ``file_finder``. Every other rule stays, so ``tests/fixtures/``
    and ``vendor/`` SQL still resolve to their real zones instead of
    defaulting to PRODUCTION.
    """
    return [
        ZoneRule(rule.zone, [p for p in rule.patterns if p != "/migrations/"])
        for rule in zone_rules
        if any(p != "/migrations/" for p in rule.patterns)
    ]


def phase_sql_security(
    path: Path, lang: LangRuntimeContract
) -> tuple[list[DetectorEntry], dict[str, int]]:
    """Run the SQL-grammar security checks over discovered ``.sql`` files.

    ``.sql`` is in no language plugin's ``extensions``, so it is in no
    ``file_finder`` feed either -- and the RLS-bypass check the TypeScript
    detector carries was gated on ``filepath.endswith(".sql")``. A check that
    can never receive its input is not coverage: a Supabase project shipped an
    unguarded ``CREATE VIEW`` and the scan reported the security dimension
    clean. This phase asks for SQL directly instead of waiting for it to be
    handed over.

    Why not widen ``file_finder``: that feed is what the zone map, the
    prewarm fingerprint, the file-health/duplication denominators and the
    review-context builders all read, so every ``.sql`` line would start
    counting toward dimensions that parse TypeScript -- and the TS zone rules
    map ``/migrations/`` to GENERATED, whose detector policy skips
    ``security``, so the finding would be dropped again one layer later.

    What the RLS check does NOT cover (disclosed in every finding's
    remediation as well): it reasons per window -- from one ``CREATE VIEW`` to
    the next -- not per statement, and the vouch test is name-blind: ANY
    ``security_invoker = true`` text inside the window clears the nearest
    preceding ``CREATE VIEW``, whatever view that clause actually names. Two
    consequences a reader must know:

    1. False negative: in ``CREATE VIEW a`` / ``CREATE VIEW b`` /
       ``ALTER VIEW a SET (security_invoker = true)``, the ALTER names the
       FIRST view but lands in b's window (the last view's window runs to
       end-of-file). Result: guarded ``a`` is flagged because its own window
       lacks the clause, and unguarded ``b`` is silently cleared -- no finding
       exists to carry a caveat, which is why the caveat lives in every
       finding instead.
    2. A migration that the check cleared while containing ``ALTER VIEW`` is
       unverified until the ``WITH (security_invoker = true)`` clause is
       confirmed inline on the view's own definition.

    Statement-level parsing (which view each clause names) is out of scope
    here; until it exists, inline ``WITH`` is the only trusted spelling.

    Deliberately contributes NO potential. ``_run_phases`` merges phase
    potentials with ``dict.update``, so returning ``{"security": n}`` here
    would overwrite the shared Security phase's denominator -- the number the
    security dimension's check count is derived from. SQL findings are charged
    against that population rather than silently redefining it.
    """
    sql_files = find_sql_files(path)
    if not sql_files:
        return [], {}
    # A dedicated map, not ``lang.zone_map``: that one is built from the TS
    # feed, so every SQL key is absent from it and ``FileZoneMap.get`` answers
    # PRODUCTION for an unknown path. ``tests/fixtures/rls_seed.sql`` would
    # then be scanned *and* stamped production, charging a failure against a
    # population that never contained it.
    sql_zone_map = FileZoneMap(
        sql_files,
        _sql_zone_rules(list(getattr(lang, "zone_rules", None) or [])),
        rel_fn=rel_to_project,
    )
    result = detect_ts_security(sql_files, sql_zone_map)
    issues = _entries_to_issues(
        "security",
        result.entries,
        include_zone=True,
        zone_map=sql_zone_map,
    )
    _log_phase_summary(
        "sql security", issues, result.population_size, "files scanned"
    )
    return issues, {}


class TypeScriptConfig(LangConfig):
    def detect_lang_security_detailed(self, files, zone_map):
        result = detect_ts_security(files, zone_map)
        return LangSecurityResult(
            entries=result.entries,
            files_scanned=result.population_size,
        )

    def __init__(self):
        super().__init__(
            name="typescript",
            extensions=TS_EXTENSIONS,
            exclusions=TS_EXCLUSIONS,
            default_src=TS_DEFAULT_SRC,
            build_dep_graph=deps_detector_mod.build_dep_graph,
            entry_patterns=TS_ENTRY_PATTERNS,
            barrel_names=TS_BARREL_NAMES,
            phases=[
                DetectorPhase("Logs", phase_logs, detector_ids=("logs",)),
                DetectorPhase("Unused (tsc)", phase_unused, detector_ids=("unused",)),
                # knip is an npx-launched external tool with a hard 120 s
                # subprocess ceiling (`knip_adapter._run_knip`), so it belongs
                # with the other tool phases that a fast scan may skip
                # (Duplicates, Boilerplate duplication, next lint). Declared
                # unskippable, `--skip-slow`/`--profile ci` paid that ceiling
                # while stdout reported "Fast scan — slow phases ... skipped".
                DetectorPhase(
                    "Dead exports",
                    phase_exports,
                    slow=True,
                    detector_ids=("exports",),
                ),
                DetectorPhase(
                    "Deprecated", phase_deprecated, detector_ids=("deprecated",)
                ),
                DetectorPhase(
                    "Structural analysis",
                    phase_structural,
                    detector_ids=("structural", "flat_dirs", "props"),
                ),
                DetectorPhase(
                    "Coupling + single-use + patterns + naming",
                    phase_coupling,
                    detector_ids=(
                        "single_use",
                        "cycles",
                        "orphaned",
                        "facade",
                        "coupling",
                        "patterns",
                        "naming",
                    ),
                ),
                *_ts_treesitter_phases(),
                detector_phase_signature(),
                detector_phase_test_coverage(),
                DetectorPhase(
                    "Code smells",
                    phase_smells,
                    detector_ids=("smells", "react"),
                ),
                *framework_phases("typescript"),
                detector_phase_security(),
                # After the shared Security phase on purpose: it contributes no
                # potential, so it must never be the phase that lands last and
                # overwrites the "security" denominator with dict.update.
                DetectorPhase(
                    "SQL security", phase_sql_security, detector_ids=("security",)
                ),
                *shared_subjective_duplicates_tail(),
            ],
            fixers=get_ts_fixers(),
            get_area=get_area,
            detect_commands=ts_commands_mod.get_detect_commands(),
            boundaries=[
                BoundaryRule("shared/", "tools/", "shared→tools"),
            ],
            typecheck_cmd="npx tsc --noEmit",
            file_finder=iter_typescript_sources,
            large_threshold=TS_LARGE_THRESHOLD,
            complexity_threshold=TS_COMPLEXITY_THRESHOLD,
            default_scan_profile="full",
            detect_markers=["package.json"],
            external_test_dirs=["tests", "test", "__tests__"],
            test_file_extensions=[".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"],
            review_module_patterns_fn=ts_review_module_patterns,
            review_api_surface_fn=ts_review_api_surface,
            review_guidance=TS_REVIEW_GUIDANCE,
            holistic_review_dimensions=TS_HOLISTIC_REVIEW_DIMENSIONS,
            migration_pattern_pairs=TS_MIGRATION_PATTERN_PAIRS,
            migration_mixed_extensions=TS_MIGRATION_MIXED_EXTENSIONS,
            extract_functions=_ts_extract_functions,
            zone_rules=TS_ZONE_RULES,
        )


def register() -> None:
    """Register TypeScript language config + hooks through an explicit entrypoint."""
    register_full_plugin(
        "typescript",
        TypeScriptConfig,
        test_coverage=ts_test_coverage_hooks,
    )


def register_hooks() -> None:
    """Register TypeScript hook modules without language-config bootstrap."""
    register_lang_hooks("typescript", test_coverage=ts_test_coverage_hooks)


Config = TypeScriptConfig


__all__ = [
    "Config",
    "TS_HOLISTIC_REVIEW_DIMENSIONS",
    "TS_MIGRATION_MIXED_EXTENSIONS",
    "TS_MIGRATION_PATTERN_PAIRS",
    "TS_REVIEW_GUIDANCE",
    "TS_ZONE_RULES",
    "TypeScriptConfig",
    "register",
    "register_hooks",
]
