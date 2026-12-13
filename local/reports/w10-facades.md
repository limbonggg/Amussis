# Facade API redesign (A1) — report

Base: consolidation tip `6f9ef9b` on `fix/facade-api-redesign` (worktree `/home/viclatez/w10-facades`). Not committed, not pushed — architect integrates. 36 files changed, +255/−182.

## Item 1 — completion_decisions (22 names)

Before: `engine/_plan/triage/validation/completion_decisions.py` defined 22 `_private` helpers; `engine/plan_triage.py` promoted them verbatim through `_COMPLETION_DECISION_EXPORTS` + a lazy `f"_{name}"` map (owner stayed private, facade owned the public name — laundering).

After:
- All 22 renamed public **at the owner** (underscore dropped): `auto_confirm_enrich_for_complete`, `auto_confirm_stage_for_complete`, `completion_clusters_valid`, `completion_strategy_valid`, `confirm_existing_stages_valid`, `confirm_note_valid`, `confirm_strategy_valid`, `confirmed_text_or_error`, `find_all_trivial_clusters`, `first_missing_recorded_stage`, `manual_cluster_names`, `note_cites_new_issues_or_error`, `require_enrich_stage_for_complete`, `require_organize_stage_for_complete`, `require_prior_strategy_for_confirm`, `require_sense_check_stage_for_complete`, `required_completion_stages_valid`, `resolve_completion_strategy`, `resolve_confirm_existing_strategy`, `resolve_strategy_input`, `strategy_valid_or_error`, `validate_cluster_dependency_cycles`. Owner `__all__` now lists them public; internal call sites updated.
- `_COMPLETION_DECISION_EXPORTS` and the `f"_{name}"` lazy-update block deleted from `plan_triage.py`. The 22 names joined the existing `completion_decisions` lazy-export group (identical in/out names — plain re-export, no laundering).
- Consumers (`app/.../completion_policy.py` 15, `app/.../completion_stages.py` 7) keep importing from `amussis.engine.plan_triage` (the sanctioned door); emit/confirm_stage injection signatures unchanged.

Design decision (deviation from the recon's direct-owner-import sketch, verified by running the ratchet): the plan facade rule sanctions only `plan_triage`/`plan_state`/`plan_ops` for app code, with `_plan.lifecycle` the sole exemption pinned by `test_plan_rule_exemptions_are_pinned`. Repointing the two app files straight at `_plan...completion_decisions` grew plan pairs 64→85 and failed `facade_lint --check`. The identical-name lazy-group promotion keeps the public API honest at the owner while the ratchet stays at 64. Direct owner imports would require a new exemption + pin + §4 edit; recorded as the alternative if the architect prefers it.

Exceptions verified:
- `first_missing_recorded_stage`: live internal callers (now public `first_missing_recorded_stage` called by `require_enrich/sense_check/organize_stage_for_complete` in the owner); the app wrapper in `completion_stages.py` had no live external caller and was deleted as a pure passthrough (three test patch targets updated to the public name).
- `manual_cluster_names` shadow: the engine name (all manual clusters, no issue filtering) collided by string with `organize_rendering._manual_cluster_names` (manual clusters **with issues**, `open_review_ids` param) used by the dashboard. They live in different modules with different signatures; after the rename the engine name is public in its owner and exported via `plan_triage`, while the organize/dashboard helper keeps its private name in its own module. No import collision: `completion_stages._manual_cluster_names` wrapper deleted, dashboard/organize untouched.

Pure passthroughs deleted from the app adapters: `completion_policy._required_completion_stages_valid`, `_validate_cluster_dependency_cycles`, `_find_all_trivial_clusters`; `completion_stages._manual_cluster_names`, `_first_missing_recorded_stage` (no live callers; test updated to call the engine function).

## Item 2 — placeholder_assessment

Before: `_placeholder_assessment` in `engine/_scoring/subjective/core.py`, promoted as `_placeholder_assessment as placeholder_assessment` in `state_scoring.py`; two engine-internal importers imported the private name directly.

After: renamed public at the owner (`placeholder_assessment`, added to owner `__all__`); the two internal importers (`state_integration_denominators.py`, `state_integration_dimensions.py`) and the in-file call sites now use the public name; `state_scoring.py` import is plain (no alias). Mirrored-predicate docstrings in `stale.py`, `holistic_cache.py`, `shared_phases_review.py` updated. The one public external user (`app/commands/review/coverage.py`) is unchanged.

Baseline note: no facade-baseline entry covered these internal imports (both importers are inside `_scoring` itself, which the scoring rule skips as owner-internal), so the scoring baseline is unchanged at 46 — nothing to shrink at integration.

## Item 3 — registry_state live-mutation surface

Before: `languages/framework.py` exported the mutable `registry_state` module itself (`__all__` included it); app code could `clear()` the plugin registry. Consumers: `app/commands/helpers/lang.py` (`get_load_errors()`), `app/commands/langs/cmd.py` (`all_items()`), plus `engine/hook_registry.py` importing `registry.state` directly.

After: `registry_state` dropped from `framework.__all__` (module kept private as `_registry_state`); narrow accessors added on the facade — `get_load_errors()`, `all_items()`, `register_lang_hooks()`, `get_hook()`, `clear_hooks()`, `register()` — each a one-line delegation. App consumers repointed (`lang_api.get_load_errors()`, `all_items()`); patch seams in `test_lang_resolution_exit_codes.py` now patch `lang_api.get_load_errors`. `engine/hook_registry.py` now uses `framework.register_lang_hooks/get_hook/clear_hooks` via a module reference (monkeypatchable seam preserved). Tests updated: framework-accessor test asserts `dict(all_items())` and that `registry_state` is absent from `__all__`.

## Item 4 — framework facade ratchet

Before: no rule measured direct `languages._framework` imports outside the framework. Census: `languages/__init__.py` (5 statements), `engine/hook_registry.py` (1), 7 intelligence `TYPE_CHECKING LangRuntimeContract` files, 2 intelligence runtime `signal_patterns` files; the 31 L3 plugins (~114 statements) import `_framework` by design.

After:
- New `framework` rule in `tools/arch/facade_lint.py`: facade `amussis.languages.framework`, private `amussis.languages._framework`, **exempt: the 31 L3 plugin packages** (they build on the framework directly by design — the rule governs layers above L3: app/engine/intelligence). Facades and the private package itself are skipped by the existing mechanics.
- Facade exports added so every bypass has an honest door: `validate_lang_contract`, `validate_lang_structure`, `REQUIRED_DIRS`, `REQUIRED_FILES`, `register_lang_class`, `register` (all already transitively loaded by `framework`, so no new import weight), plus the five shared signal regexes re-exported plainly (`AUTH_GUARD_TOKEN_RE` etc., identical objects). `LangRuntimeContract` was already exported.
- Repointed: `languages/__init__.py` (all five statements now from `framework`), the 7 `TYPE_CHECKING` contract imports, `context_signals/auth.py` + `migration.py` (plain name imports from the facade), `engine/hook_registry.py` (item 3).
- Baseline generated honestly after repointing: `framework: 0` pairs. `MAX_BASELINE_PAIRS["framework"] = 0` pinned in `test_arch_boundaries.py` (both the dict and its §4 parity assert) and the §4 table row added in `dev/ARCHITECTURE.md`. The ratchet therefore fails on the first new above-L3 `_framework` import.
- Upward-edge note: `hook_registry` (L4) → `languages.framework` (L3) is a downward edge, so `RUNTIME_UPWARD_BY_TARGET["amussis.languages.framework"]` correctly stays 1 (`languages/__init__` L2→L3) — verified against `arch_graph.report` and the passing arch tests.
- Scaffold templates (`dev_scaffold_templates.py`) intentionally untouched: they generate L3 plugin code, and plugins are the sanctioned direct consumers; the embedded strings are not imports and were out of scope for the runtime rule (the template test pins the exact strings).

## Gates

- `facade_lint --check`: OK — work_queue 0, concerns 0, plan 64, state 261 (baseline; ceiling 272), scoring 46, framework 0.
- `ruff check .`: pass. `mypy` (scoped allowlist): pass, 609 files.
- Arch tests (`test_arch_boundaries.py` + `test_facade_state_scoring.py`): 41 passed. Touched-area tests: 316 passed.
- Broad sweep (`pytest -q`): 13485 passed, 20 skipped, **4 failed** — all 4 verified pre-existing on the base tip via stash-and-rerun: 3× `test_plan_load_repair.py` (repair-log text assertions) and 1× `test_scorecard.py` (the known PIL rendering failure, exempt per assignment).
- Laundering grep clean: no `f"_{name}"`, no `_x as x` facade aliases, no private `_placeholder_assessment`, no exported `registry_state` in the touched surface.

## Residual risk

- `state` baseline sits at 261 vs ceiling 272 (pre-existing slack, not from this change).
- Scaffold-generated plugins will import `_framework` directly — by design under the L3 exemption; if a future plugin API facade is wanted, the exemption list is the single place to tighten.
- The 3 `test_plan_load_repair` failures and the PIL scorecard failure pre-date this change (verified on base).
