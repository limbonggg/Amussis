"""Architecture instruments for amussis.

Run directly:

    python -m pytest tools/arch/test_arch_boundaries.py -q

These live in ``tools/arch/`` rather than the package test tree because they
are repository instruments, not package tests.  They are pure ``ast`` readers
plus a few ``subprocess`` probes, so they never mutate the working tree.
Wall-clock budgets are *not* here: see ``test_arch_timing.py``, which runs in
the integration job instead of the required check.

**The three scopes are not interchangeable.**  Every assertion below names the
scope it reads, because the same repo answers three different questions:

  ``--scope module``   module-scope imports only
  ``--scope runtime``  module-scope + function-local, i.e. what actually runs
                       at import time (``TYPE_CHECKING`` excluded)
  ``--scope all``      everything, including ``TYPE_CHECKING``

A cycle that exists only under ``all`` cannot execute.  Reporting one number
called "cycles" hides which scope produced it, so test names carry the scope.

**SCC size measures fatality, not direction.**  A strongly-connected component
tells you how many modules would be dragged into an import-time deadlock; it
says nothing about whether a dependency points inward or outward.  An inner
layer reaching out to an outer one is a *direction* defect and can exist with
zero cycles — see ``test_runtime_upward_edge_ratchet``.  The two instruments
answer different questions and both must hold.

Runs in the required check through ``pyproject.toml`` ``testpaths``.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import arch_graph  # noqa: E402
import facade_lint  # noqa: E402
from _probe import run_python_probe
from repo_root import repo_root  # noqa: E402

REPO = repo_root(__file__)


@pytest.fixture(scope="module")
def graph():
    adjacency, scopes = arch_graph.build_graph()
    return adjacency, scopes


def test_runtime_scope_has_no_cross_layer_import_cycles(graph) -> None:
    """Zero cross-layer SCCs on the *runtime* graph.

    Scope is ``runtime``: module-scope + function-local imports, i.e.
    everything that actually executes.  ``TYPE_CHECKING`` blocks are excluded
    because PEP 563 keeps them out of ``sys.modules`` (verified separately by
    ``test_type_checking_guards_do_not_import_at_runtime``), so they cannot
    form a runtime cycle.

    Deliberately *not* the ``all`` scope: the annotation-only cycle checked by
    ``test_all_scope_cycle_ratchet`` is real coupling but cannot execute, so it
    carries a ratchet rather than a zero target.
    """
    adjacency, scopes = graph
    data = arch_graph.report(adjacency, scopes, scope_filter="runtime")
    assert data["cross_layer_sccs"] == [], (
        "cross-layer runtime import cycle(s) found:\n"
        + "\n".join(
            "  SCC[%d]: %s" % (len(c), ", ".join(c)) for c in data["cross_layer_sccs"]
        )
    )


MAX_RUNTIME_MODULES_IN_CYCLES = 3
MAX_RUNTIME_LARGEST_SCC = 3


def test_runtime_scope_cycle_ratchet(graph) -> None:
    """Runtime-scope cycle budget.  SCC size measures fatality, not direction."""
    adjacency, scopes = graph
    data = arch_graph.report(adjacency, scopes, scope_filter="runtime")
    assert data["modules_in_cycles"] <= MAX_RUNTIME_MODULES_IN_CYCLES, (
        f"{data['modules_in_cycles']} modules sit in runtime cycles, budget is "
        f"{MAX_RUNTIME_MODULES_IN_CYCLES}"
    )
    assert data["largest_scc"] <= MAX_RUNTIME_LARGEST_SCC, (
        f"largest runtime SCC is {data['largest_scc']}, budget is "
        f"{MAX_RUNTIME_LARGEST_SCC}"
    )


MAX_STATIC_CROSS_LAYER_MODULES = 0


def test_all_scope_cycle_ratchet(graph) -> None:
    """``all`` scope: zero cross-layer cycle modules, annotations included.

    The cross-layer annotation cycle that used to separate the scopes is
    gone (the persisted coverage record now lives in the contracts port,
    so no ``TYPE_CHECKING`` edge reaches outward for a schema shape).
    The pin is therefore 0: any future cross-layer cycle — runtime or
    type-only — fails here. Intra-layer ``all``-scope SCCs (treesitter,
    review prepare, narrative types) carry no cross-layer budget.
    """
    adjacency, scopes = graph
    data = arch_graph.report(adjacency, scopes, scope_filter="all")
    assert data["cross_layer_module_count"] <= MAX_STATIC_CROSS_LAYER_MODULES, (
        f"type-level cross-layer cycle grew to "
        f"{data['cross_layer_module_count']} modules "
        f"(budget {MAX_STATIC_CROSS_LAYER_MODULES})"
    )


def test_scope_filters_are_not_interchangeable(graph) -> None:
    """``module`` <= ``runtime`` <= ``all``: each scope answers a different question.

    Guards the naming rule above.  If these ever became equal the scope
    suffixes on the cycle tests would be decoration, and a test claiming to
    measure "what executes" could silently be measuring annotations instead.
    """
    adjacency, scopes = graph
    module = arch_graph.report(adjacency, scopes, scope_filter="module")
    runtime = arch_graph.report(adjacency, scopes, scope_filter="runtime")
    everything = arch_graph.report(adjacency, scopes, scope_filter="all")
    assert module["edges"] <= runtime["edges"] <= everything["edges"], (
        "scope edge counts are not nested: "
        f"module={module['edges']} runtime={runtime['edges']} all={everything['edges']}"
    )
    assert module["sccs_gt1"] <= runtime["sccs_gt1"] <= everything["sccs_gt1"], (
        "scope SCC counts are not nested: "
        f"module={module['sccs_gt1']} runtime={runtime['sccs_gt1']} all={everything['sccs_gt1']}"
    )
    assert module["edges"] < everything["edges"], (
        "module and all scopes returned the same edge count, so the scope "
        "filter is not doing anything"
    )


def test_type_checking_guards_do_not_import_at_runtime() -> None:
    """The TYPE_CHECKING guards must remove the import, not just annotate it.

    These three modules previously pulled ``amussis.languages`` in at module
    scope.
    """
    guarded = [
        "amussis.engine.contracts.review_dimensions.providers",
        "amussis.engine.contracts.state_types",
        "amussis.engine._scoring.state_coverage",
    ]
    for module in guarded:
        code = (
            f"import sys, importlib; importlib.import_module({module!r});"
            "print(sum(1 for m in sys.modules if m.startswith('amussis.languages')))"
        )
        proc = run_python_probe(("-c", code))
        assert proc.returncode == 0, proc.stderr[:500]
        assert proc.stdout.strip() == "0", (
            f"{module} still loads {proc.stdout.strip()} amussis.languages "
            "modules at runtime"
        )


MAX_RUNTIME_UPWARD_EDGES = 5

RUNTIME_UPWARD_BY_TARGET = {
    "amussis.engine.hook_registry": 1,
    "amussis.intelligence.integrity": 1,
    "amussis.intelligence.review.dimensions.data": 2,
    "amussis.languages.framework": 1,
}


def test_runtime_upward_edge_ratchet(graph) -> None:
    """No inner layer may reach outward on the runtime graph.

    Cycle count cannot catch this: an upward edge is a *direction* defect and
    can exist with zero SCCs, which is exactly the state after the
    ``engine/contracts`` re-file (0 cross-layer runtime SCCs, 5 upward edges).
    """
    adjacency, scopes = graph
    data = arch_graph.report(adjacency, scopes, scope_filter="runtime")
    upward = data["upward_violations"]

    by_target: dict[str, int] = {}
    for _src, dst, _a, _b in upward:
        by_target[dst] = by_target.get(dst, 0) + 1
    detail = "\n".join(
        f"  {count:3d}  {target}"
        for target, count in sorted(by_target.items(), key=lambda kv: (-kv[1], kv[0]))
    )

    assert sum(RUNTIME_UPWARD_BY_TARGET.values()) == MAX_RUNTIME_UPWARD_EDGES, (
        "RUNTIME_UPWARD_BY_TARGET no longer sums to MAX_RUNTIME_UPWARD_EDGES"
    )

    grown = {
        target: count
        for target, count in by_target.items()
        if count > RUNTIME_UPWARD_BY_TARGET.get(target, 0)
    }
    assert not grown, (
        "runtime upward edges grew in: "
        + ", ".join(
            f"{t} ({c} > {RUNTIME_UPWARD_BY_TARGET.get(t, 0)})" for t, c in grown.items()
        )
        + f"\nper-target now:\n{detail}"
    )
    assert len(upward) <= MAX_RUNTIME_UPWARD_EDGES, (
        f"{len(upward)} runtime upward edges, budget is {MAX_RUNTIME_UPWARD_EDGES}"
        f"\nper-target now:\n{detail}"
    )


UNBUDGETED_ROOT_SOURCES = {"L6 app", "root"}


def test_runtime_edges_into_root_are_ratcheted_by_source_layer(graph) -> None:
    """The blind spot: ``upward_violations`` skips every edge with a ROOT endpoint.

    So an L0-L5 module importing ``amussis.state_io`` was invisible to every
    ratchet in this file (measured: 6 of 6 leaf sources).  One total budget would
    only relocate the blindness — an L0 rise could be paid for by an L6 fall — so
    each source layer holds its own.
    """
    adjacency, scopes = graph
    data = arch_graph.report(adjacency, scopes, scope_filter="runtime")
    counts = data["root_edges"]
    budgets = arch_graph.MAX_ROOT_EDGES["runtime"]

    unknown = set(counts) - set(budgets) - UNBUDGETED_ROOT_SOURCES
    assert not unknown, (
        f"edges into ROOT from layer(s) with no budget and no exemption: "
        f"{sorted(unknown)} — add them to MAX_ROOT_EDGES (or to the exempt list "
        f"with a reason).  Counts now: {counts}"
    )

    grown = {
        layer: (counts.get(layer, 0), budget)
        for layer, budget in budgets.items()
        if counts.get(layer, 0) > budget
    }
    assert not grown, (
        "edges into unplaced (ROOT) modules grew: "
        + ", ".join(f"{layer} {now} > {budget}" for layer, (now, budget) in grown.items())
        + f"\nby source layer now: {counts}"
    )


def test_root_edges_counts_what_upward_violations_skips() -> None:
    """The gap itself, on a synthetic graph, so the fix is pinned and not inferred."""
    adjacency = {
        "amussis.base.search.query": {"amussis.state_io"},
        "amussis.app.cli": {"amussis.state_io"},
    }
    assert arch_graph.upward_violations(adjacency) == [], (
        "precondition: upward_violations is expected to skip ROOT targets"
    )
    counted = arch_graph.root_edges(adjacency)
    assert counted["L0 base"] == [
        ("amussis.base.search.query", "amussis.state_io")
    ]
    assert counted["L6 app"] == [("amussis.app.cli", "amussis.state_io")]


def test_entry_points_are_l6_and_root_still_means_unplaced() -> None:
    """Map the entry points, keep the sentinel: ROOT is "unplaced", not a layer."""
    assert arch_graph.layer_of("amussis.cli") == arch_graph.L6_APP
    assert arch_graph.layer_of("amussis.__main__") == arch_graph.L6_APP
    assert arch_graph.layer_of("amussis.state_io") == arch_graph.ROOT
    assert arch_graph.layer_of("amussis.something_new") == arch_graph.ROOT


def test_nothing_below_l6_imports_the_entry_points(graph) -> None:
    """The remap is only free because it is true; this is that claim, pinned.

    ``amussis.cli`` is imported by ``amussis.__main__`` alone (both L6), and
    nothing imports ``amussis.__main__``.  If that ever changes, the entry
    points stop being free to place at the top and this test says so.
    """
    adjacency, _ = graph
    importers = {
        src
        for src, targets in adjacency.items()
        for dst in targets
        if dst in arch_graph.ENTRY_MODULES
    }
    assert importers <= {"amussis.__main__"}, (
        "entry points gained importers, so promoting them to L6 is no longer "
        f"cost-free: {sorted(importers)}"
    )


def test_lang_manifest_matches_registry() -> None:
    """``LANG_NAMES`` must equal the real registry, or help text lies.

    This is the whole cost of the static manifest: adding a language plugin
    without adding it to ``app/cli_support/lang_manifest.py`` must fail here
    rather than silently omitting it from ``--help``.

    Measured in a *fresh interpreter*.  ``available_langs()`` reads a
    process-wide registry, and tests elsewhere in the suite register throwaway
    plugins into it — ``tests/lang/common/
    test_generic_plugin_integrations.py`` registers ``test_scoring_1`` and
    ``test_scoring_2``.  Those are cleaned up now by that file's
    ``clean_generic_registry`` fixture, but this assertion must not inherit
    that promise: a fresh interpreter is the only state whose correctness does
    not depend on a fixture somebody might weaken or delete.  A required check
    that depends on test-lifetime state is worse than no check: it
    fails for a reason unrelated to the manifest.
    """
    code = (
        "import json;"
        "from amussis.app.cli_support.lang_manifest import LANG_NAMES;"
        "from amussis.languages import available_langs;"
        "print(json.dumps({'manifest': sorted(LANG_NAMES),"
        " 'registry': sorted(available_langs())}))"
    )
    proc = run_python_probe(("-c", code))
    assert proc.returncode == 0, proc.stderr[:500]
    payload = json.loads(proc.stdout)
    real = payload["registry"]
    manifest = payload["manifest"]
    assert manifest == real, (
        "lang_manifest.LANG_NAMES is out of sync with the registry.\n"
        f"  missing from manifest: {sorted(set(real) - set(manifest))}\n"
        f"  stale in manifest:     {sorted(set(manifest) - set(real))}"
    )


def test_help_text_lists_every_language() -> None:
    """``--help`` must advertise every language the manifest knows."""
    from amussis.app.cli_support.lang_manifest import LANG_NAMES

    proc = run_python_probe(("-m", "amussis", "--help"))
    assert proc.returncode == 0, proc.stderr[:500]
    missing = [name for name in LANG_NAMES if name not in proc.stdout]
    assert not missing, f"--help omits languages: {missing}"


def test_facade_bypass_ratchet() -> None:
    """A facade is legitimate only if bypassing it fails a test.

    The baseline may only shrink; adding an import of a private package from
    outside it fails here.
    """
    assert facade_lint.main(["--check"]) == 0


MAX_BASELINE_PAIRS = {
    "work_queue": 0,
    "plan": 2,
    "state": 14,
    "scoring": 25,
    "concerns": 0,
    "framework": 0,
}


def test_facade_baseline_lives_beside_its_linter() -> None:
    """The baseline is found relative to the linter, so the two must not separate.

    Guards the one hazard of relocating this tree: ``facade_lint`` resolves the
    baseline with ``Path(__file__).with_name(...)``.  Move the JSON without the
    module (or the reverse) and ``load_baseline`` returns ``{}`` — which reads as
    "no baseline", so ``--check`` reports every existing site as new and the
    ratchet is gone without a single test going red for the right reason.
    """
    assert facade_lint.BASELINE.is_file(), (
        f"{facade_lint.BASELINE} is missing: --check would compare against an "
        "empty baseline and report every existing bypass as new"
    )
    assert facade_lint.BASELINE.parent == TOOLS


def test_baseline_keys_are_ratcheted_rules_only() -> None:
    """A deprecated rule must not own ratchet memory."""
    ratcheted = {str(r["name"]) for r in facade_lint.RULES if not r.get("deprecated")}
    deprecated = {str(r["name"]) for r in facade_lint.RULES if r.get("deprecated")}
    keys = set(facade_lint.load_baseline())

    assert not (keys & deprecated), (
        f"baseline carries deprecated rules: {sorted(keys & deprecated)} — "
        "deprecated rules are reported, never ratcheted"
    )
    assert keys <= ratcheted, (
        f"baseline has keys that are not ratcheted rules: {sorted(keys - ratcheted)}"
    )


def test_deprecated_rule_set_is_pinned() -> None:
    """``"deprecated": True`` is a one-line policy change; make it a visible one.

    That single added line silently removes a rule from ``collect()``, i.e. from
    the ratchet.  Pinning the set means the change cannot land as a config tweak:
    it has to edit this assertion, and a reviewer reads it as policy.

    Both 1.x shims (``engine/scoring.py``, ``engine/concerns.py``) are deleted,
    so the pinned set is empty; re-adding a deprecated rule is a policy decision.
    """
    deprecated = {str(r["name"]) for r in facade_lint.RULES if r.get("deprecated")}
    assert deprecated == set(), (
        "the deprecated rule set changed; this is a policy decision, not a config "
        f"tweak — got {sorted(deprecated)}, pinned at []"
    )


REVOKED_PLAN_EXEMPTIONS = (
    "amussis.engine._plan.triage.plan_state_access",
    "amussis.engine._plan.triage.coverage",
    "amussis.engine._plan.triage.observe_batches",
    "amussis.engine._plan.triage.stage_queue",
    "amussis.engine._plan.triage.stages.records",
    "amussis.engine._plan.triage.stages.evidence_parsing",
    "amussis.engine._plan.triage.stages.helpers",
    "amussis.engine._plan.triage.validation.reflect_accounting",
    "amussis.engine._plan.triage.validation.backlog_decisions",
    "amussis.engine._plan.triage.validation.enrich_checks",
    "amussis.engine._plan.triage.validation.enrich_quality",
    "amussis.engine._plan.triage.validation.organize_policy",
    "amussis.engine._plan.triage.validation.decision_messages",
    "amussis.engine._plan.triage.validation.completion_decisions",
    "amussis.engine._plan.triage.validation.stage_decisions",
)


def test_plan_rule_exemptions_are_pinned() -> None:
    """The only sanctioned private-plan import is lifecycle derivation."""
    plan_rule = next(rule for rule in facade_lint.RULES if rule["name"] == "plan")
    exempt = plan_rule.get("exempt")
    assert isinstance(exempt, list)
    assert set(exempt) == {"amussis.engine._plan.lifecycle"}


@pytest.mark.parametrize("target", REVOKED_PLAN_EXEMPTIONS)
def test_plan_rule_revokes_triage_exemptions(target: str) -> None:
    """Triage internals are reachable only through the public plan facades."""
    plan_rule = next(rule for rule in facade_lint.RULES if rule["name"] == "plan")
    exempt = plan_rule.get("exempt") or ()
    assert target not in exempt, (
        f"{target} is still exempt from the plan facade ratchet; only "
        "amussis.engine._plan.lifecycle may be exempt"
    )


def test_baseline_entries_are_importer_to_target_pairs() -> None:
    """Every entry must be a real ``importer -> target`` pair, not free text.

    A malformed entry can never match a live pair, so it silently widens the
    allowance instead of failing.
    """
    bad = []
    for name, sites in facade_lint.load_baseline().items():
        for site in sites:
            importer, _, target = site.partition(" -> ")
            if not target or not importer.startswith("amussis.") or not target.startswith(
                "amussis."
            ):
                bad.append(f"{name}: {site!r}")
    assert not bad, "malformed baseline entries:\n" + "\n".join(bad[:10])


def test_baseline_sizes_do_not_grow() -> None:
    """The allowance may only shrink."""
    baseline = facade_lint.load_baseline()
    grown = {
        name: (len(baseline.get(name, [])), budget)
        for name, budget in MAX_BASELINE_PAIRS.items()
        if len(baseline.get(name, [])) > budget
    }
    assert not grown, "facade_baseline.json grew: " + ", ".join(
        f"{name} {now} > {budget}" for name, (now, budget) in grown.items()
    )

def test_upward_edge_budgets_match_the_architecture_record() -> None:
    """The upward-edge ceilings are policy values, pinned once here.

    They are not measurements: the ratchets above read them as allowances, so
    editing one silently widens what passes. docs/development/ARCHITECTURE.md §3 tabulates
    the same numbers; a change here must move the doc table in the same commit.
    """
    assert MAX_RUNTIME_UPWARD_EDGES == 5, (
        "upward-edge ceiling changed — update docs/development/ARCHITECTURE.md §3 "
        "(the ≤5 cap and the direction-rule prose) in the same change"
    )
    assert RUNTIME_UPWARD_BY_TARGET == {
        "amussis.engine.hook_registry": 1,
        "amussis.intelligence.integrity": 1,
        "amussis.intelligence.review.dimensions.data": 2,
        "amussis.languages.framework": 1,
    }, (
        "per-target upward ceilings changed — update docs/development/ARCHITECTURE.md §3 "
        "(the Target/Ceiling table) in the same change"
    )


def test_cycle_budgets_match_the_architecture_record() -> None:
    """The cycle ceilings are policy values, not the measured graph state."""
    assert MAX_RUNTIME_MODULES_IN_CYCLES == 3, (
        "runtime cycle module budget changed — update docs/development/ARCHITECTURE.md §3 "
        "('1 runtime SCC holding 3 modules (largest 3)' sentence) in the "
        "same change"
    )
    assert MAX_RUNTIME_LARGEST_SCC == 3, (
        "largest runtime SCC budget changed — update docs/development/ARCHITECTURE.md §3 "
        "('1 runtime SCC holding 3 modules (largest 3)' sentence) in the "
        "same change"
    )
    assert MAX_STATIC_CROSS_LAYER_MODULES == 0, (
        "cross-layer cycle budget changed — update docs/development/ARCHITECTURE.md §3 "
        "('The cross-layer cycle budget is 0') in the same change"
    )


def test_root_edge_budgets_match_the_architecture_record() -> None:
    """Per-layer root-edge ceilings, matching the §3 table exactly."""
    assert arch_graph.MAX_ROOT_EDGES == {
        "runtime": {
            "L0 base": 1,
            "L2 languages/_framework": 10,
            "L3 languages/<lang>": 13,
            "L4 engine": 7,
            "L5 intelligence": 16,
        },
    }, (
        "root-edge ceilings changed — update docs/development/ARCHITECTURE.md §3 "
        "(the per-layer ceiling row) in the same change"
    )
    # L6 app and root are the entry-point layers; adding any other layer here
    # would silently exempt its root edges from the budget above.
    assert UNBUDGETED_ROOT_SOURCES == {"L6 app", "root"}, (
        "root-edge exemption set changed — update docs/development/ARCHITECTURE.md §3 "
        "('L6 and root-to-root edges are measured and printed but deliberately "
        "unbudgeted' paragraph and its `UNBUDGETED_ROOT_SOURCES` sentence) in "
        "the same change"
    )


def test_facade_budgets_match_the_architecture_record() -> None:
    """Facade bypass ceilings, matching the §4 private-package table exactly."""
    assert MAX_BASELINE_PAIRS == {
        "work_queue": 0,
        "concerns": 0,
        "plan": 2,
        "state": 14,
        "scoring": 25,
        "framework": 0,
    }, (
        "facade bypass budgets changed — update docs/development/ARCHITECTURE.md §4 "
        "(the Budget column) in the same change"
    )


def test_cli_harness_scrubs_exactly_the_hostile_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The CLI child environment cannot drift from the suite's scrub list.

    ``cli_env`` builds an explicit environment for child processes, so it must
    remove exactly what ``pytest_configure`` removes from the parent: a
    hand-copied list silently re-admits a developer's ``AMUSSIS_*`` export
    (``AMUSSIS_COMPACT_STATE`` was already missing from the copy). Comparing
    the two tuples alone is true by construction, so the scrub loop is
    exercised for real: every hostile key is poisoned first and none may
    survive, apart from the values ``cli_env`` deliberately sets.
    """
    from amussis import conftest
    from amussis.tests import _cli_harness

    assert _cli_harness.SCRUBBED_ENV_KEYS == conftest._HOSTILE_ENV
    poisoned = "poisoned-by-the-scrub-test"
    for key in conftest._HOSTILE_ENV:
        monkeypatch.setenv(key, poisoned)
    env = _cli_harness.cli_env(tmp_path / "root", tmp_path)
    survivors = {
        key: env[key]
        for key in conftest._HOSTILE_ENV
        if env.get(key) == poisoned
    }
    assert survivors == {}


_RATCHET_BOUNDARY_TESTS = frozenset(
    {
        "test_runtime_scope_has_no_cross_layer_import_cycles",
        "test_runtime_scope_cycle_ratchet",
        "test_all_scope_cycle_ratchet",
        "test_scope_filters_are_not_interchangeable",
        "test_type_checking_guards_do_not_import_at_runtime",
        "test_runtime_upward_edge_ratchet",
        "test_runtime_edges_into_root_are_ratcheted_by_source_layer",
        "test_root_edges_counts_what_upward_violations_skips",
        "test_entry_points_are_l6_and_root_still_means_unplaced",
        "test_nothing_below_l6_imports_the_entry_points",
        "test_lang_manifest_matches_registry",
        "test_help_text_lists_every_language",
        "test_facade_bypass_ratchet",
        "test_facade_baseline_lives_beside_its_linter",
        "test_baseline_keys_are_ratcheted_rules_only",
        "test_deprecated_rule_set_is_pinned",
        "test_plan_rule_exemptions_are_pinned",
        "test_plan_rule_revokes_triage_exemptions",
        "test_baseline_entries_are_importer_to_target_pairs",
        "test_baseline_sizes_do_not_grow",
        "test_upward_edge_budgets_match_the_architecture_record",
        "test_cycle_budgets_match_the_architecture_record",
        "test_root_edge_budgets_match_the_architecture_record",
        "test_facade_budgets_match_the_architecture_record",
        "test_cli_harness_scrubs_exactly_the_hostile_env",
        "test_ratchet_assertions_still_exist",
        "test_ratchet_census_flags_unlisted_and_missing_guards",
        "test_ratchet_census_detects_class_and_async_guards",
        "test_ratchet_tests_are_collected_and_executed",
    }
)
_RATCHET_STATE_UMBRELLA_TESTS = frozenset(
    {
        "test_state_umbrella_surface_is_pinned",
        "test_state_score_snapshot_has_no_stealth_exception",
        "test_state_umbrella_ratchet_flags_growth",
    }
)
_RATCHET_FILESIZE_TESTS = frozenset(
    {
        "test_filesize_ratchet",
        "test_filesize_baseline_lives_beside_its_linter",
        "test_filesize_baseline_entries_are_honest",
        "test_filesize_baseline_size_does_not_grow",
        "test_filesize_limit_matches_the_convention",
        "test_filesize_verdict_flags_new_grown_and_stale",
    }
)
_RATCHET_FACADE_STATE_SCORING_TESTS = frozenset(
    {
        "test_state_scoring_rule_contract_is_pinned",
        "test_state_scoring_rules_flag_private_package_imports",
    }
)
_RATCHET_LIFECYCLE_SIGNALS_TESTS = frozenset(
    {
        "test_signal_fields_match_legacy_keywords",
        "test_derive_display_phase_is_equivalent_over_full_signal_space",
        "test_promoted_execution_outranks_every_other_signal",
        "test_signals_are_immutable",
    }
)
_RATCHET_TYPECHECK_TESTS = frozenset(
    {
        "test_allowlist_entries_exist_and_coverage_does_not_shrink",
        "test_allowlist_is_clean",
        "test_unlisted_round_budgets_do_not_grow",
        "test_every_top_level_package_is_allowlisted_or_budgeted",
    }
)
_RATCHET_MODULES = {
    "tools/arch/test_arch_boundaries.py": _RATCHET_BOUNDARY_TESTS,
    "tools/arch/test_facade_state_scoring.py": _RATCHET_FACADE_STATE_SCORING_TESTS,
    "tools/arch/test_lifecycle_signals.py": _RATCHET_LIFECYCLE_SIGNALS_TESTS,
    "tools/arch/test_state_umbrella_ratchet.py": _RATCHET_STATE_UMBRELLA_TESTS,
    "tools/arch/test_filesize_ratchet.py": _RATCHET_FILESIZE_TESTS,
    "tools/arch/test_typecheck_ratchet.py": _RATCHET_TYPECHECK_TESTS,
}
# Architecture test modules deliberately outside the ratchet census.  The
# reason is required and asserted non-empty: an exemption is a reviewed
# decision, not a place to park a module nobody wants to pin.
_RATCHET_EXEMPT_MODULES = {
    "tools/arch/test_arch_timing.py": (
        "not in testpaths: wall-clock cold-start budgets run in the "
        "integration job, not the required check (see its module docstring)"
    ),
}
_RATCHET_PARAMETER_COUNTS = {
    "test_plan_rule_revokes_triage_exemptions": len(REVOKED_PLAN_EXEMPTIONS),
}
RATCHET_TESTS = frozenset().union(*_RATCHET_MODULES.values())


def _is_collectable_test_class(node: ast.ClassDef) -> bool:
    """True when pytest collects methods defined directly in *node*."""
    if not node.name.startswith("Test"):
        return False
    return not any(
        isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name == "__init__"
        for item in node.body
    )


def _class_test_names(node: ast.ClassDef) -> set[str]:
    if not _is_collectable_test_class(node):
        return set()
    return {
        f"{node.name}::{item.name}"
        for item in node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name.startswith("test_")
    }


def _defined_test_names(path: Path) -> set[str]:
    """Pytest-collectable test ids defined in *path*, qualified by class.

    Only definitions pytest actually collects count: module-level ``test_*``
    functions and ``test_*`` methods on a ``Test*`` class without
    ``__init__``.  Class methods are qualified (``TestC::test_method``) so a
    same-named module function cannot satisfy a pinned guard, and functions
    nested inside other functions or non-test classes are excluded because
    pytest never reaches them.  ``async def`` tests are collectable too.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                names.add(node.name)
        elif isinstance(node, ast.ClassDef):
            names |= _class_test_names(node)
    return names


def _junit_test_key(module: str, pinned: str) -> tuple[str, str]:
    """Map a pinned test id to pytest's ``(classname, test name)`` JUnit key."""
    class_part, _, method = pinned.rpartition("::")
    if not class_part:
        return module, pinned
    return f"{module}.{class_part.replace('::', '.')}", method


def _ratchet_module_census(
    tools: Path = TOOLS, *, root: Path = REPO
) -> list[str]:
    """Every problem with the ``tools/arch`` ratchet census, one line each.

    Each ``test_*.py`` module in *tools* must be listed in ``_RATCHET_MODULES``
    or exempted with a documented reason, and each listed module must exist.
    Module keys are POSIX paths relative to *root* (the repository root by
    default), so the census never labels a supplied root with a hardcoded
    ``tools/arch/`` prefix.  For a listed module the defined tests must equal
    the pinned set in both directions: deleting a pinned guard and adding an
    unpinned one are the same defect, because neither is protected from the
    next deletion.
    """
    root = root.resolve()
    module_paths = {
        path.resolve().relative_to(root).as_posix(): path
        for path in sorted(tools.glob("test_*.py"))
    }
    present = set(module_paths)
    problems: list[str] = []
    problems.extend(
        f"{relative}: listed in _RATCHET_MODULES but missing"
        for relative in sorted(set(_RATCHET_MODULES) - present)
    )
    problems.extend(
        f"{relative}: not listed in _RATCHET_MODULES and not exempt"
        for relative in sorted(
            present - set(_RATCHET_MODULES) - set(_RATCHET_EXEMPT_MODULES)
        )
    )
    problems.extend(
        f"{relative}: exempt but missing"
        for relative in sorted(set(_RATCHET_EXEMPT_MODULES) - present)
    )
    for relative, reason in sorted(_RATCHET_EXEMPT_MODULES.items()):
        if not reason.strip():
            problems.append(f"{relative}: exempt without a documented reason")
    for relative, pinned in sorted(_RATCHET_MODULES.items()):
        path = module_paths.get(relative)
        if path is None:
            continue
        defined = _defined_test_names(path)
        problems.extend(
            f"{relative}::{name}: pinned but not defined"
            for name in sorted(pinned - defined)
        )
        problems.extend(
            f"{relative}::{name}: defined but not pinned"
            for name in sorted(defined - pinned)
        )
    return problems


def test_ratchet_assertions_still_exist() -> None:
    """No guard may be deleted silently.

    The census is bidirectional and module-complete: every
    ``tools/arch/test_*.py`` is listed or exempted with a reason, and every
    test in a listed module is pinned.  ``test_arch_timing.py`` is the only
    exemption: it is not in ``testpaths``, so its wall-clock budgets run in the
    integration job and a name there could never be observed by the required
    check.
    """
    problems = _ratchet_module_census()
    assert not problems, (
        f"{len(problems)} architecture guard census problem(s):\n  "
        + "\n  ".join(problems)
        + "\nDeleting a ratchet is how a ratchet becomes decoration; if a budget "
        "genuinely went away, remove the name from _RATCHET_MODULES in the same "
        "commit."
    )


def test_ratchet_census_flags_unlisted_and_missing_guards(monkeypatch) -> None:
    """The census itself is load-bearing, so prove the guard notices removal.

    Monkeypatches the census input rather than the working tree: dropping a
    module from ``_RATCHET_MODULES`` stands for deleting that file and its
    ``testpaths`` entry, and adding a phantom guard name stands for deleting
    one test from a listed module.  The proof goes through
    ``test_ratchet_assertions_still_exist`` itself, not only its helper.
    """
    monkeypatch.delitem(_RATCHET_MODULES, "tools/arch/test_facade_state_scoring.py")
    monkeypatch.setitem(
        _RATCHET_MODULES,
        "tools/arch/test_filesize_ratchet.py",
        _RATCHET_MODULES["tools/arch/test_filesize_ratchet.py"]
        | {"test_removed_guard"},
    )
    with pytest.raises(AssertionError) as excinfo:
        test_ratchet_assertions_still_exist()
    message = str(excinfo.value)
    assert (
        "tools/arch/test_facade_state_scoring.py: not listed in "
        "_RATCHET_MODULES and not exempt"
    ) in message
    assert (
        "tools/arch/test_filesize_ratchet.py::test_removed_guard: "
        "pinned but not defined"
    ) in message


def test_ratchet_census_detects_class_and_async_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Class/async guards count with qualified ids; uncollectable defs do not.

    A line-anchored ``^def test_...`` regex only saw module-level functions
    and let a Test-class method or coroutine guard slip past the pinned set.
    Pytest also cannot collect nested functions, plain classes, or Test classes
    with ``__init__``, and bare names let a module function satisfy a pinned
    class method.  The probe exercises each distinction below a
    ``tools/arch``-shaped root.
    """
    probe_root = tmp_path / "tools" / "arch"
    probe_root.mkdir(parents=True)
    probe = probe_root / "test_probe_ratchet.py"
    probe.write_text(
        "def test_pinned() -> None:\n"
        "    def test_nested_guard() -> None:\n"
        "        pass\n"
        "\n"
        "def helper() -> None:\n"
        "    def test_nested_helper_guard() -> None:\n"
        "        pass\n"
        "\n"
        "class NotATestClass:\n"
        "    def test_plain_class_guard(self) -> None:\n"
        "        pass\n"
        "\n"
        "class TestWithInit:\n"
        "    def __init__(self) -> None:\n"
        "        pass\n"
        "\n"
        "    def test_init_class_guard(self) -> None:\n"
        "        pass\n"
        "\n"
        "class TestCollectable:\n"
        "    def test_pinned_class_guard(self) -> None:\n"
        "        pass\n"
        "\n"
        "    def test_unpinned_class_guard(self) -> None:\n"
        "        pass\n"
        "\n"
        "    def test_shared_name(self) -> None:\n"
        "        pass\n"
        "\n"
        "def test_shared_name() -> None:\n"
        "    pass\n"
        "\n"
        "async def test_unpinned_async_guard() -> None:\n"
        "    pass\n",
        encoding="utf-8",
    )
    assert _defined_test_names(probe) == {
        "test_pinned",
        "test_shared_name",
        "TestCollectable::test_pinned_class_guard",
        "TestCollectable::test_unpinned_class_guard",
        "TestCollectable::test_shared_name",
        "test_unpinned_async_guard",
    }
    module = sys.modules[__name__]
    monkeypatch.setattr(
        module,
        "_RATCHET_MODULES",
        {
            "tools/arch/test_probe_ratchet.py": frozenset(
                {
                    "test_pinned",
                    "TestCollectable::test_pinned_class_guard",
                    "TestCollectable::test_shared_name",
                }
            )
        },
    )
    monkeypatch.setattr(module, "_RATCHET_EXEMPT_MODULES", {})

    problems = _ratchet_module_census(tools=probe_root, root=tmp_path)

    assert problems == [
        "tools/arch/test_probe_ratchet.py::TestCollectable::"
        "test_unpinned_class_guard: defined but not pinned",
        "tools/arch/test_probe_ratchet.py::test_shared_name: "
        "defined but not pinned",
        "tools/arch/test_probe_ratchet.py::test_unpinned_async_guard: "
        "defined but not pinned",
    ]


def _ratchet_configured_rel_files() -> list[str]:
    rel_files = list(_RATCHET_MODULES)
    configured = set(
        tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))[
            "tool"
        ]["pytest"]["ini_options"]["testpaths"]
    )
    missing_paths = sorted(set(rel_files) - configured)
    assert not missing_paths, (
        "ratchet guard file(s) missing from pyproject.toml testpaths: "
        f"{missing_paths}"
    )
    return rel_files


def _ratchet_expected_modules() -> tuple[dict[str, str], set[str]]:
    assert len(RATCHET_TESTS) == sum(
        len(names) for names in _RATCHET_MODULES.values()
    ), "ratchet guard partition overlaps"
    expected = {
        name: rel.removesuffix(".py").replace("/", ".")
        for rel, names in _RATCHET_MODULES.items()
        for name in names
        if name != "test_ratchet_tests_are_collected_and_executed"
    }
    expected_names = RATCHET_TESTS - {"test_ratchet_tests_are_collected_and_executed"}
    assert set(expected) == expected_names, (
        "ratchet guard module map is incomplete: "
        f"{sorted(expected_names - set(expected))}"
    )
    return expected, expected_names


def _run_ratchet_pytest(
    rel_files: list[str],
    junit: Path,
    expected_names: set[str],
) -> None:
    selected = {name.rpartition("::")[2] for name in expected_names}
    k_expr = " or ".join(sorted(selected))
    try:
        proc = run_python_probe(
            (
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                "-k",
                k_expr,
                f"--junitxml={junit}",
            )
        )
    except subprocess.TimeoutExpired as exc:
        raise AssertionError(
            f"ratchet guard run timed out after {exc.timeout}s for "
            f"{', '.join(rel_files)}\nstdout:\n{exc.stdout}\nstderr:\n{exc.stderr}"
        ) from exc
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _parse_ratchet_junit(
    junit: Path,
) -> tuple[dict[tuple[str, str], set[str]], dict[tuple[str, str], set[str]]]:
    executed: dict[tuple[str, str], set[str]] = {}
    skipped: dict[tuple[str, str], set[str]] = {}
    for case in ET.parse(junit).iter("testcase"):
        full_name = case.attrib.get("name", "")
        base = full_name.split("[", 1)[0]
        key = (case.attrib.get("classname", ""), base)
        if any(child.tag in {"failure", "error"} for child in case):
            continue
        if any(child.tag == "skipped" for child in case):
            skipped.setdefault(key, set()).add(full_name)
            continue
        executed.setdefault(key, set()).add(full_name)
    return executed, skipped


def _ratchet_result_problems(
    expected_keys: set[tuple[str, str]],
    expected_counts: dict[tuple[str, str], int],
    executed: dict[tuple[str, str], set[str]],
    skipped: dict[tuple[str, str], set[str]],
) -> list[str]:
    problems: list[str] = []
    for module, name in sorted(expected_keys):
        key = (module, name)
        skipped_cases = sorted(skipped.get(key, set()))
        if skipped_cases:
            problems.append(f"{module}::{name} skipped {skipped_cases}")
            continue
        expected_count = expected_counts[key]
        ran = executed.get(key, set())
        if len(ran) != expected_count:
            problems.append(
                f"{module}::{name} expected {expected_count} case(s), "
                f"executed {len(ran)}"
            )
    return problems


def test_ratchet_tests_are_collected_and_executed(tmp_path: Path) -> None:
    """Every listed guard must run, not merely exist as source text.

    ``test_ratchet_assertions_still_exist`` checks ``def name(`` text; this
    runs the ratchet modules in a child pytest and reads its JUnit report,
    proving each listed test is collected, executed, and not skipped on this
    tree.  The child excludes this test to avoid recursing into itself.

    The 120 s bound is the pinned probe contract enforced by
    ``amussis/tests/ci/test_arch_probe_timeouts.py``.  It equals the typecheck
    guards' own per-mypy allowance, so a hung mypy is cut by whichever bound
    fires first; either way the failure names the file set and captured output.
    """
    rel_files = _ratchet_configured_rel_files()
    expected, expected_names = _ratchet_expected_modules()
    expected_keys = {
        _junit_test_key(module, name)
        for name, module in expected.items()
    }
    expected_counts = {
        _junit_test_key(module, name): _RATCHET_PARAMETER_COUNTS.get(name, 1)
        for name, module in expected.items()
    }
    junit = tmp_path / "ratchet.xml"
    _run_ratchet_pytest(rel_files, junit, expected_names)
    executed, skipped = _parse_ratchet_junit(junit)
    problems = _ratchet_result_problems(
        expected_keys, expected_counts, executed, skipped
    )
    assert not problems, (
        f"{len(problems)} architecture guard(s) were not fully executed:\n  "
        + "\n  ".join(problems)
    )


