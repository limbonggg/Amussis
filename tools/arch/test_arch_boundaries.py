"""Phase-0 architecture instruments (PLAN-B §6 Phase 0).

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

import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import arch_graph  # noqa: E402
import facade_lint  # noqa: E402
from repo_root import repo_root  # noqa: E402

REPO = repo_root(__file__)


# ---------------------------------------------------------------------------
# §1.2 layer rule: no cross-layer import cycles
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def graph():
    adjacency, scopes = arch_graph.build_graph()
    return adjacency, scopes


def test_runtime_scope_has_no_cross_layer_import_cycles(graph) -> None:
    """PLAN-B §2.5 target: zero cross-layer SCCs on the *runtime* graph.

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


#: Ratchet on the runtime graph.  Baseline after PLAN-B S1+S2: 4 SCCs,
#: 13 modules in cycles, largest 6.
MAX_RUNTIME_MODULES_IN_CYCLES = 13
MAX_RUNTIME_LARGEST_SCC = 6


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


#: The static graph still contains one annotation-only cross-layer cycle of 34
#: modules (engine/languages/base/root).  It cannot execute, but it is a real
#: type-level coupling and must not grow.  Removing it needs the §5 domain
#: relocation workstream, not a type guard.
# 34 was the pre-capability-honesty floor. 35 buys one thing: a lazily-imported
# tree-sitter lookup inside generic_support.capabilities, which is what lets
# capability_report name the phases a host is missing when the tree-sitter
# package has never been imported. That warning is load-bearing -- without it a
# degraded host scores a subset of phases while reporting nothing. Trading one
# annotation-only cycle member for a truthful score is the right side of that
# trade; the runtime graph is still 0.
MAX_STATIC_CROSS_LAYER_MODULES = 35


def test_all_scope_cycle_ratchet(graph) -> None:
    """``all`` scope: the annotation-only cycle is real coupling, not fatal.

    This is where the scopes disagree: cross-layer cycle modules are 0 under
    ``runtime`` and 35 under ``all``, because ``TYPE_CHECKING`` edges cannot
    execute.  Ratcheting the ``all`` number separately keeps that difference
    visible instead of folding it into one "cycles" figure that means neither.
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
    """The S2 guards must remove the import, not just annotate it.

    PLAN-B §2.3 requires proof that ``TYPE_CHECKING`` genuinely defers: these
    three modules previously pulled ``amussis.languages`` in at module scope.
    """
    guarded = [
        "amussis.base.subjective_dimensions_providers",
        "amussis.engine._state.schema_types",
        "amussis.engine._scoring.state_coverage",
    ]
    for module in guarded:
        code = (
            f"import sys, importlib; importlib.import_module({module!r});"
            "print(sum(1 for m in sys.modules if m.startswith('amussis.languages')))"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True
        )
        assert proc.returncode == 0, proc.stderr[:500]
        assert proc.stdout.strip() == "0", (
            f"{module} still loads {proc.stdout.strip()} amussis.languages "
            "modules at runtime"
        )


# ---------------------------------------------------------------------------
# §7 layering: no inner layer reaches outward (runtime scope)
# ---------------------------------------------------------------------------

#: Runtime upward edges: an inner layer importing from a layer further out.
#:
#: These are the *real* layering defect, and they are not the same thing as the
#: 369 facade pairs in ``facade_baseline.json``.  Every one of those pairs is an
#: ``app -> engine`` (L6 -> L4) edge, which the 7-layer model permits; treating
#: them as violations would mean wrapping a facade around a dependency that was
#: already pointing the right way.
#:
#: 69 before the ``engine/policy -> engine/contracts`` re-file.  39 of those were
#: the single ``engine.policy.zones`` target: a module whose only imports are
#: ``base.output.fallbacks`` (L0) and its own data module, i.e. a true L1 leaf
#: that was merely filed under ``engine/``.  Re-filing it as L1 removed all 39
#: without changing a line of logic.
#:
#: Ratchet: may only shrink.  Remaining work is P1.2 (``make_issue`` out of
#: ``_state/filtering.py``, 17 edges) and the observability lane.
#:
#: 30 -> 29: ``base.output.issues`` no longer imports
#: ``engine._state.issue_semantics`` (the render cluster that used
#: ``is_triage_finding`` was deleted), so that target is at zero.
#:
#: 29 -> 27: the per-target budget had drifted above reality — measured at the
#: time of the 30 ceiling, ``_scoring.policy.core`` was already 1 (not 3) and
#: ``issue_semantics`` 1.  Pinning the measured counts removes 3 edges of
#: phantom allowance; only 1 of the 3 (``issue_semantics``) came from the
#: render-cluster deletion, the other 2 were stale before it.
MAX_RUNTIME_UPWARD_EDGES = 27

#: Per-target breakdown so a regression names the module that grew rather than
#: only reporting a total.  Sums to ``MAX_RUNTIME_UPWARD_EDGES``.
RUNTIME_UPWARD_BY_TARGET = {
    "amussis.engine._state.filtering": 17,
    "amussis.engine.hook_registry": 3,
    "amussis.engine._scoring.policy.core": 1,
    "amussis.intelligence.review.dimensions.data": 2,
    "amussis.engine._state.schema_types_issues": 2,
    "amussis.intelligence.integrity": 1,
    "amussis.languages.framework": 1,
}


def test_runtime_upward_edge_ratchet(graph) -> None:
    """No inner layer may reach outward on the runtime graph.

    Cycle count cannot catch this: an upward edge is a *direction* defect and
    can exist with zero SCCs, which is exactly the state after the
    ``engine/contracts`` re-file (0 cross-layer runtime SCCs, 27 upward edges).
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


# ---------------------------------------------------------------------------
# §7b F2: edges into an unplaced (ROOT) module are counted, by source layer
# ---------------------------------------------------------------------------

#: Layers whose ROOT edges are reported but not budgeted: the app layer wiring
#: state is the designed direction, and root-to-root is shim-on-shim.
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


# ---------------------------------------------------------------------------
# §3.2 static manifest accuracy
# ---------------------------------------------------------------------------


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
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True
    )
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

    proc = subprocess.run(
        [sys.executable, "-m", "amussis", "--help"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr[:500]
    missing = [name for name in LANG_NAMES if name not in proc.stdout]
    assert not missing, f"--help omits languages: {missing}"


# ---------------------------------------------------------------------------
# §4 facade rule: private packages are not public API
# ---------------------------------------------------------------------------


def test_facade_bypass_ratchet() -> None:
    """A facade is legitimate only if bypassing it fails a test.

    The baseline may only shrink; adding an import of a private package from
    outside it fails here.
    """
    assert facade_lint.main(["--check"]) == 0


# ---------------------------------------------------------------------------
# §4b the ratchet's memory: guards on facade_baseline.json itself
# ---------------------------------------------------------------------------
#
# ``--check`` compares the tree against a file the same PR can rewrite, so the
# memory is only as trustworthy as the guard on the file.  These five hold it
# still inside the required check, without relying on a separate admission
# policy that could drift away from this instrument.

#: Pinned baseline size per rule.  Adding an entry is how a new bypass becomes
#: permanent, and ``--check`` cannot see that — it is comparing against the file
#: it is allowed to rewrite.  Growth fails here; tightening (removing stale
#: entries) passes.  Accepting a bypass for real means editing this table, which
#: puts the decision in a diff a reviewer reads instead of inside 42 KB of JSON.
MAX_BASELINE_PAIRS = {"work_queue": 111, "plan": 231}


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


def test_plan_rule_exemptions_are_pinned() -> None:
    """The sanctioned private-plan imports are policy, not a config tweak."""
    plan_rule = next(rule for rule in facade_lint.RULES if rule["name"] == "plan")
    exempt = plan_rule.get("exempt")
    assert isinstance(exempt, list)
    assert set(exempt) == {
        "amussis.engine._plan.lifecycle",
        "amussis.engine._plan.triage.plan_state_access",
        "amussis.engine._plan.triage.review_coverage",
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
        # Wave 60 decision cores: the completion/confirm decisions live in the
        # engine, the app shells only render them, so app command adapters are
        # the intended consumers of these modules too.
        "amussis.engine._plan.triage.validation.decision_messages",
        "amussis.engine._plan.triage.validation.completion_decisions",
        "amussis.engine._plan.triage.validation.stage_decisions",
    }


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


# ---------------------------------------------------------------------------
# §4c the guards themselves: a deleted assertion cannot pass
# ---------------------------------------------------------------------------
#
# Every ratchet above is a test, and a deleted test does not fail.  Pinning the
# names closes the deletion hole for this file: removing or renaming a guard
# means editing this set, which is a diff a reviewer reads.  Adding a test here
# is not required — only removing one is.
RATCHET_TESTS = frozenset(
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
        "test_baseline_entries_are_importer_to_target_pairs",
        "test_baseline_sizes_do_not_grow",
    }
)


def test_ratchet_assertions_still_exist() -> None:
    """No guard may be deleted silently.

    ``test_arch_timing.py`` is deliberately absent: it is not in ``testpaths``,
    so a name here could never be observed by the required check.
    """
    defined = {name for name in globals() if name.startswith("test_")}
    missing = sorted(RATCHET_TESTS - defined)
    assert not missing, (
        f"{len(missing)} architecture guard(s) disappeared: {missing}.  Deleting a "
        "ratchet is how a ratchet becomes decoration — if the budget genuinely "
        "went away, remove the name from RATCHET_TESTS in the same commit."
    )


# ---------------------------------------------------------------------------
# §3.3 cold-start budget — moved out of the required check
# ---------------------------------------------------------------------------
# ``test_cold_start_within_budget`` and ``test_import_cli_stays_lean`` now live
# in ``test_arch_timing.py``.  They measure a wall clock, so a slower runner can
# fail them for reasons that are not a defect here; a required check that fails
# for the runner's reasons teaches people to re-run until green.  The budgets
# themselves are unchanged and still run — in ``integration.yml``, not on every
# pull request.

