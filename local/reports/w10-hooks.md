# A6 — hook_registry seam breadth (D-F decision): collapsed to the single-hook reality

Branch `fix/hook-seam-contract` in `/home/viclatez/w10-hooks`. No commit, no push.

## Verdict on the audit claim: CONFIRMED (with one nuance)

The audit said the seam's breadth is an illusion: a public multi-hook write
door exists, but exactly one hook registration path is exercised.
Evidence (repo-wide grep for `get_lang_hook|resolve_lang_hook|register_lang_hooks|clear_lang_hooks|register_hook|get_hook`, i.e. every reader and writer):

**Readers of the seam (`amussis/engine/hook_registry.py`):**
- Exactly ONE production caller: `amussis/engine/detectors/test_coverage/_lang_loader.py:21` —
  `resolve_lang_hook(lang_name, "test_coverage")`, the test-coverage detector's
  language-hook loader. No other production module imports the engine
  `hook_registry` at all.
- Test-only readers: `amussis/tests/core/test_hook_registry.py` (8 tests),
  `amussis/languages/go/tests/test_init.py` (`get_lang_hook("go","test_coverage")` x3),
  `amussis/languages/rust/tests/test_init.py` (x1). Every read in the repo
  asks for `"test_coverage"`; the only other hook_name ever passed is
  `"no_such_hook"` in one negative test asserting the `absent` status.
- Runtime upward edges into `amussis.engine.hook_registry` measured with
  `tools/arch/arch_graph.py --scope runtime`: **1** (the `_lang_loader` above).

**Writers:**
- All 8 full plugins (`python`, `typescript`, `csharp`, `cxx`, `dart`,
  `gdscript`, `go`, `rust`) register through
  `amussis.languages._framework.registry.state.register_lang_hooks` — either
  directly (`register_fn` bodies) or via `register_full_plugin`, which calls
  that same state function. Generic plugins write through the identical state
  function (`generic_support/core.py:195`). Every writer passes only
  `test_coverage=`.
- The engine module's own `register_lang_hooks` had **zero production
  callers**. Its only call sites were two fakes inside
  `amussis/tests/core/test_hook_registry.py`, plus the scaffold template
  string in `amussis/app/commands/dev_scaffold_templates.py` (which taught
  newly generated plugins to import the dead door). `clear_lang_hooks` was
  likewise test-only.
- The internal framework `register_hook(lang, hook_name, hook)` is called
  from exactly one production line (`state.py:88`, always with
  `"test_coverage"`) plus test seeding (`amussis/tests/lang/common/`).

Nuance the audit understated: `get_lang_hook`/`resolve_lang_hook` accept an
arbitrary `hook_name: str`, so the *read* side is generic by design, and the
`HookResolution` degraded-read distinction ("absent" vs "unavailable") is
load-bearing for the one live consumer (it drives scan-time coverage-loss
reporting). So the honest contract is NOT "delete the registry" — it is
"one exercised hook kind, read-only seam, writes live with the framework
that owns the plugin registry". The dead part was precisely the public
write door.

## Changes

1. **`amussis/engine/hook_registry.py`** — removed `register_lang_hooks` and
   `clear_lang_hooks` (the dead public write door) and their `__all__`
   entries. Kept `get_lang_hook`, `resolve_lang_hook`, `HookResolution`,
   `HookResolutionStatus`. Module docstring now states the seam contract:
   what it exists for (detector→language behavior crossing without upward
   imports, with the lazy bootstrap), what it deliberately is NOT (not a
   plugin bus, not a write door), and the residual read-side simplification
   path (collapsing `get_lang_hook`/`resolve_lang_hook` pending the
   degraded-read behavior question). The docstring records the budget
   rationale: the arch budget is deliberately tighter than the detector
   module count so the crossing cannot widen into a general dependency.
2. **`amussis/app/commands/dev_scaffold_templates.py`** — generated plugins
   now import `register_lang_hooks` from
   `amussis.languages._framework.registry.state` (where every real plugin
   registers) instead of the removed engine door. The generated
   `register_hooks()` body is otherwise unchanged and now actually works
   against a live door.
3. **`amussis/tests/core/test_hook_registry.py`** — the two fake modules
   seed through `registry_state.register_lang_hooks` (already imported);
   the seven `clear_lang_hooks()` resets became a local `_clear_lang_hooks()`
   helper that clears through the framework state + the module's
   `_BOOTSTRAP_FAILURES_LOGGED` set. One test renamed
   (`test_register_lang_hooks_supports_module_register_entrypoint` →
   `test_bootstrap_runs_module_register_entrypoint`) since it tests the
   bootstrap path, not the door. Behavior assertions unchanged.
4. **`amussis/tests/commands/dev/test_dev_scaffold_templates_direct.py`** —
   the one import-string assertion re-pointed at the framework state.
5. **Arch budget tightened** (`tools/arch/test_arch_boundaries.py`,
   `RUNTIME_UPWARD_BY_TARGET`): `amussis.engine.hook_registry` **3 → 1**
   (the measured runtime count, which was already 1 before this change —
   the old pin carried +2 phantom headroom for readers that never existed);
   `MAX_RUNTIME_UPWARD_EDGES` **27 → 25** to keep `sum == MAX` true. Both
   pins inside `test_upward_edge_budgets_match_the_architecture_record`
   updated in the same change. All other rows untouched — their ceilings
   are real headroom over measured counts and a separate decision.
6. **Docs moved with the pin** (per `AGENTS.md` keep-alive rule):
   `dev/ARCHITECTURE.md` (≤27→≤25 in 5 places; the seam row now reads
   "the test-coverage detector resolves language hooks through the
   documented seam; registration lives in the language framework, not
   here"; the stale "Current measurements: 24 … against the 27 ceiling"
   line corrected to the measured 6 against 25, naming the exact
   command `python tools/arch/arch_graph.py --scope runtime` and that
   the count is that runtime-scope measurement) and `AGENTS.md` (27→25
   in both places). `dev/PACKAGE_INTERNALS.md`'s stale "three detector
   modules are allowed to reach L4" corrected to the single
   `resolve_lang_hook(lang, "test_coverage")` crossing.

   **Follow-up correction (reviewer-caught, verified by re-grep):** the
   first docs pass missed two residual "27" mentions in
   `dev/PACKAGE_INTERNALS.md` ("capped at 27" L85 and "the 27 budgeted
   exceptions" L100) and two already-stale decision-table rows in
   `dev/ARCHITECTURE.md` (L2 "9 pinned L4 edges", L3 "11 pinned edges").
   Measured against the runtime graph before rewriting them:
   **0** upward edges target `_state.filtering` (its 9 adjacency sources
   are all L4-intra-layer, L5-downward, or ROOT — none upward), the only
   measured L2→L4 edge is `generic_support.registration` →
   `_scoring.policy.core` (1), and L3→L4 measures **0**. The rows now
   state those measured counts and flag the `filtering` ceiling as
   headroom, not use. Post-fix grep for "27" across `AGENTS.md`,
   `dev/ARCHITECTURE.md`, `dev/PACKAGE_INTERNALS.md`,
   `tools/arch/test_arch_boundaries.py` returns only the unrelated "272"
   facade-bypass count. Arch file + hook registry tests re-run green
   (49 passed).

## Gates

- Scoped suites: **94 passed** — `tools/arch/test_arch_boundaries.py` (full
  file), `amussis/tests/core/test_hook_registry.py`,
  `test_dev_scaffold_templates_direct.py`, go/rust `test_init.py`,
  `test_hook_degradation.py`, `test_test_coverage_heuristics.py`.
- `lint-imports`: 3 kept, 0 broken. `ruff check` on touched files: clean.
  `mypy` on touched files: no issues.
- Broad sweep (`python -m pytest -q`): **13472 passed, 20 skipped, 1
  failed**. The single failure is
  `amussis/tests/scoring/test_scorecard.py::TestScorecardRendering::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
  — the known pre-existing PIL rendering degradation, exempt per the shared
  contract; it does not touch the seam (verified: it fails identically on
  the scorecard text-wrapping path, unrelated to hook resolution).
- Post-edit grep: zero remaining references to the removed door outside the
  framework state; import probe confirms both names are absent from the
  engine module while the read door is intact.

## Residual risk / notes

- The read side keeps two entrypoints (`get_lang_hook` collapsing the
  distinction, `resolve_lang_hook` reporting it). Documented in the module
  docstring as the residual simplification; collapsing them requires
  deciding whether the test-coverage detector's degraded-read reporting
  stays, which is a scan-behavior decision outside this change's scope.
- `state.register_hook(lang, hook_name, hook)` remains a generic internal
  write primitive (one production call, always `"test_coverage"`). It is
  the framework's own seeding primitive (also used by test fixtures to
  restore state), so it stays — but if a future change wants the single
  hook kind enforced in types, that is where it would land.
- No user-facing behavior change: resolution, bootstrap failure logging,
  and degraded reporting are byte-for-byte the same code paths.
