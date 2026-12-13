# Convoy — Amussis internal code quality (codequality lens)

Scope: read-only audit of `amussis/` (1009 runtime modules) against
`AGENTS.md` Code Conventions, `dev/ARCHITECTURE.md` §1-4/7,
`dev/PACKAGE_INTERNALS.md`. Not duplicated from
`local://reports/bractea-v2-findings.md` (live-cycle defects D-enrich/D1 are
unaffected). Method: `ast`/`ast_grep`-style structural scans in `/tmp`-style
inline python, `grep` census. No `amussis scan` run; no repo edits.

## Verdict in one line

The ratcheted architecture (layers, facades, frozen legacy surface) is in
good shape — the weakest spots are (a) the ≤500-LOC split convention has
no tree-wide ratchet and 46 modules sit over it, (b) the `detect_*` /
`detect_*_result` naming contract is violated in both directions by the
two Python tool adapters and inverted in TypeScript dead-exports, and
(c) ~19 public names are exported in `__all__` with zero runtime/test
callers (dead public surface that the frozen-surface discipline elsewhere
explicitly forbids growing).

---

## Findings (prioritized)

### P2-1. ≤500 LOC convention: 46 modules over, only the config split is ratcheted
- Rule as documented: `AGENTS.md:167-168` — "Oversized module → structural
  split: facade keeps the public names (`zone.py` → `zone_impl/`), **new
  siblings stay ≤500 LOC**". The qualifier is *new siblings*, i.e. a split
  duty, not a tree-wide ceiling. The only machine check is
  `amussis/tests/core/test_config_facade_split.py:61-68`
  (`__init__.py ≤200`, the four config siblings `≤500`). No equivalent test
  exists in `tools/arch/` (grep for `500`/line-budget there finds only
  facade-pair budgets).
- Census (runtime only, `tests/`+`data/` excluded): **46 modules >500 LOC,
  93 >400 LOC**. Over-500 list (lines, top-level defs):
  `engine/_state/schema.py:965(39)`, `intelligence/review/importing/parse.py:922(28)`,
  `engine/_state/persistence.py:921(31)`, `engine/_state/merge_issues.py:920(15)`,
  `languages/python/detectors/import_linter_adapter.py:911(24)`,
  `languages/python/test_coverage.py:805(32)`, `base/discovery/source.py:772(30)`,
  `engine/_plan/triage/validation/completion_decisions.py:747(25)`,
  `intelligence/review/importing/coverage.py:741(17)`,
  `engine/_plan/triage/stages/evidence_parsing.py:723(22)`,
  `engine/_plan/scan_issue_reconcile.py:710(22)`,
  `app/commands/review/importing/cmd.py:707(16)`, … down to
  `base/registry/catalog_entries.py:510(0 defs — pure data catalog, exempt by nature)`.
- Why it matters / severity calibration: this is **not** a tree-wide
  violation of the written rule (pre-existing modules are grandfathered;
  `catalog_entries.py` at 510 lines with 0 defs proves a naive ceiling
  would be wrong). The defect is *enforcement asymmetry*: the config split
  got a ratchet because "the facade carried implementation"
  (`test_config_facade_split.py:56`), while larger logic modules
  (`schema.py` 965 lines / 37 defs; `parse.py` 922 / 25 defs;
  `persistence.py` 921 / 31 defs) have none, so a future split sibling can
  silently re-bloat past 500 with no failing gate. Longest single functions
  reinforce the same point: `validate_review_issue_payload` 249 lines
  (`intelligence/review/importing/contracts_validation.py:90`),
  `upsert_issues` 243 (`engine/_state/merge_issues.py:626`),
  `merge_scan` 200 (`engine/_state/merge.py:200`),
  `refuse_nested_state_entries` 196
  (`app/commands/helpers/state_tree_containment.py:97`).
- Fix: extend the `test_config_facade_split` pattern — a ratchet that
  (i) pins today's >500 set as an explicit allowlist that may only shrink,
  and (ii) fails any *new* module/sibling >500. Split candidates in order:
  `schema.py` (repair/normalize helpers already cluster at :257-477 vs
  :508-662 vs :733-965), `parse.py` (sanitize cluster :247-375 vs validate
  cluster :398-755 vs entry :758-922), `cli.py:651` (`main` funnel :531-647
  + checkout guards :230-302 are separable).

### P2-2. `detect_*` naming contract violated both ways; TS dead-exports inverted
- Contract (`AGENTS.md` Naming/shape contracts): bare
  `detect_*(data, config) -> list[dict]` returns findings only;
  status-carrying variants "take the `_result` suffix and return their
  subject's carrier", exemplars `detect_deprecated_result`,
  `detect_dead_exports_result`, `detect_unused_result`,
  `detect_with_ruff_smells_result`, `detect_with_knip_result`.
- Verified compliant exemplars: `detect_unused` (`python/detectors/unused.py:131`)
  returns `(entries,total)` and delegates to `detect_unused_result:146`
  which adds the `reason` element; `detect_with_ruff_smells:121 -> list|None`
  delegates to `detect_with_ruff_smells_result:103 -> RuffSmellsResult`.
- Violation A — status carrier without suffix: `detect_with_bandit`
  (`languages/python/detectors/bandit_adapter.py:520`) returns
  `BanditScanResult` (class at :156, carries run status); caller
  `languages/python/_security.py:86`. `detect_with_import_linter`
  (`languages/python/detectors/import_linter_adapter.py:791`) returns
  `ImportLinterResult` (class :626). Both are exactly the "status-carrying"
  shape the contract reserves for `_result`; neither has a bare findings-only
  sibling, so a reader must open the body to learn the return is not
  `list[dict]`.
- Violation B — inverted pair: `detect_dead_exports`
  (`languages/typescript/detectors/exports.py:44`) returns
  `DeadExportsResult` (status-carrying tuple subclass, :18) while
  `detect_dead_exports_result:63` returns the plain 3-tuple
  `(entries,total,reason)`. The `_result` name sits on the *less*
  carrier-like function. The docstring at :44-61 explains why (two-tuple
  unpack compatibility + monkeypatch tolerance), and `phases_basic.py:73-82`
  already documents patched-tuple tolerance (`getattr(...,"status",None)`
  is `None`). So this is a deliberate, documented inversion — but it means
  the contract sentence "`detect_dead_exports_result` carry run status"
  (`AGENTS.md`) is false for this pair: the status lives on the bare name.
- Impact: contract readers (and agents generating new detectors from
  AGENTS.md) will mis-name new adapters; the cost is exactly the confusion
  the suffix was introduced to prevent. P2, not P1: all call sites are
  correct today (grep-verified); no behavior bug.
- Fix: rename bandit/import-linter carriers to
  `detect_with_bandit_result` / `detect_with_import_linter_result`
  (keep thin bare wrappers if a findings-only view is wanted, mirroring
  ruff_smells), and either swap the TS pair or amend AGENTS.md to name
  `DeadExportsResult` as the documented exception. Do not do both silently.

### P2-3. Dead public surface: 19 `__all__`-exported names with no caller anywhere
- Census: 2,576 public top-level defs; token-count==1 over the whole tree
  leaves only `pytest_unconfigure` (`conftest.py:99`, pytest hook — exempt).
  The real dead set is count==2 where the second mention is only an
  `__all__` string or a docstring. Verified per-name (runtime mentions +
  test mentions both zero beyond def+`__all__`/docstring):
  `build_review_session_baseline` (`intelligence/review/coordinator.py:90`,
  `__all__`:199), `evaluate_session_baseline_drift` (coordinator.py:107),
  `cluster_allows_ephemeral_execution` (`engine/_plan/cluster_semantics.py:153`),
  `default_display_names_map` (`engine/contracts/review_dimensions/metadata.py:193`),
  `find_js_and_jsx_files` (`base/discovery/source.py:717`) — sibling
  finders (`find_ts_files:680`, `find_py_files:741`) are used, this one is not,
  `format_persona_block`/`resolve_persona` (`intelligence/review/personas.py:55,48`),
  `indent_fenced_block` (`base/prompt_text.py:283`),
  `iter_missing_features`/`missing_readme_doctest_harnesses`
  (`languages/rust/detectors/cargo_policy.py:105,115`),
  `last_real_review_timestamp` (`engine/_plan/triage/core.py:25`),
  `max_batch_issues_for_dimension_count` (`intelligence/review/feedback_contract.py:14`),
  `parse_value_check_decision_ledger` (`engine/_plan/triage/stages/evidence_parsing.py:608`),
  `sample_auto_clusters` (`engine/_plan/triage/observe_batches.py:72`),
  `set_query_file` (`base/search/query_paths.py:19`; `__all__`:25 lists it,
  nothing calls it — `query_file_path` is the used door),
  `shared_phase_labels` (`languages/framework.py:43`; facade export, no consumer),
  `show_concern_count` (`app/commands/scan/reporting/summary.py:444`),
  `subjective_assessment_store` (`intelligence/review/state_payloads.py:27`),
  `clear_repository_root_cache_for_tests` (`base/config/operator.py:573`;
  docstring-only mention at :216 — note siblings
  `clear_zone_override_warning_cache_for_tests:557` follow the same
  test-helper pattern, so this one is lower-confidence).
- Why it matters per conventions: repo culture is "frozen surface may only
  shrink" (`state.py:9-11`, 81 names; ratchet
  `tests/engine/test_planning_public_contract_direct.py:129-141` pins
  ≤21 legacy importers, currently 20). Dead `__all__` exports violate the
  spirit in the opposite direction: they look like supported API, deter
  deletion (`tools/arch` anti-deletion ratchet only guards the ratchets
  themselves), and inflate the facade contract that
  `test_config_facade_split.py` otherwise pins by identity.
  [INFERENCE] several were likely public-API-for-tests that lost their
  test; either way they now mislead.
- Fix: delete the 19 (confirm `clear_repository_root_cache_for_tests`
  against operator tests first), or if any is an intended external seam,
  pin it with a test that calls it. Add a count-ratchet like the legacy
  importer one so the set can only shrink.

### P3-4. `from __future__ import annotations`: 142 missing, 16 substantive
- Convention (`AGENTS.md` Typing): "`from __future__ import annotations`
  at the top of essentially every module". Census: 142 runtime modules
  lack it; ~126 are `__init__.py`/empty/data (acceptable — no annotations
  to defer). **16 substantive modules >40 lines lack it**, led by
  `languages/rust/detectors/_shared.py:355` (imports start at :4, no
  future import), `languages/python/extractors.py:304`,
  `languages/python/detectors/ruff_cli.py:268`,
  `languages/typescript/fixers/vars.py:214`,
  `app/output/visualize.py:203`, `state.py:184`, `state_ops.py:130`,
  `languages/typescript/detectors/exports.py:103`.
- Correctness note (why P3 not P2): Python ≥3.11 per `AGENTS.md`, so
  `X | None` annotations evaluate fine at runtime; nothing breaks today.
  But `state.py`/`state_ops.py`/`state_scoring.py` are facade/door modules
  whose whole job is re-export identity (cf. `test_config_facade_split`
  "identical object" pin) — missing-future there is inert, still a
  convention miss. Counter-evidence handled: `base/config/operator.py:47`,
  `zone_scope.py:46`, `import_linter_adapter.py:42`, `prompt_text.py:46`
  *do* carry it after long module docstrings — an earlier `:2000`-char
  window undercounted; the 16 above were re-verified with a full-file check.
- Fix: add the import to the 16 (mechanical, 1 line each); optionally a
  lint ratchet mirroring the existing Ruff `select=["E9","F63","F7","F82"]`
  style. Do not churn the ~126 `__init__` files.

### P3-5. Legacy `amussis.state` umbrella: 20 runtime importers, ratchet allows 21
- `state.py:1-11` declares itself "frozen re-export surface… may only
  shrink"; `__all__` currently holds exactly 81 names (verified by count).
  Ratchet `tests/engine/test_planning_public_contract_direct.py:129`
  pins ≤21 runtime importers of either idiom; actual = **20**
  (`from amussis import state as state_mod` in e.g.
  `app/commands/scan/{helpers,preflight,wontfix,coverage}.py`,
  `app/commands/{suppress,exclude}.py`, `engine/_work_queue/synthetic_workflow.py:157`,
  …). Not a violation — budget compliant — but the docstring says
  "twenty-odd runtime modules", and the canonical doors
  (`state_io`/`state_ops`/`state_scoring`/`state_score_snapshot`,
  `PACKAGE_INTERNALS.md`) exist precisely to retire this. Migration of the
  20 is the single largest remaining facade-leakage item; each migrated
  importer should decrement the ratchet in the same commit.
- Related positive: `app/` imports of `engine._*` privates are exactly the
  2 documented `_plan.lifecycle` exemptions
  (`app/commands/helpers/{hermes.py:12,transition_messages.py:9}`) —
  ARCHITECTURE.md §4 honored. All other `_plan/_state/_scoring/_work_queue`
  direct imports are engine-internal (one L4 cluster by design, §2) or
  through documented facades; `languages.* -> _framework` (339 imports) is
  the designed plugin-framework reach, with `languages/framework.py:1-5`
  as the facade for non-package consumers.

### P3-6. `render_workflow_table -> str` breaks the render/format contract (sole offender)
- Contract (`AGENTS.md`): "`render_*` writes to stdout and returns `None`;
  a function that returns text or an object is `format_*`."
  Full-tree AST sweep (top-level + nested): exactly one `render_*` returns
  a value — `render_workflow_table` (`app/commands/dev_workflow.py:258`,
  `-> str`, caller `print(render_workflow_table(metrics))` at :296).
  Zero `format_* -> None` offenders. Correct exemplar:
  `format_scorecard` (`app/output/scorecard_parts/draw.py:374`, returns
  image object) — properly `format_*`.
- Fix: rename to `format_workflow_table`. Trivial, but it's the only
  offender, so the contract is otherwise clean.

### P3-7. `cmd_review_coverage(args, state, lang)` is the sole `cmd_*` signature deviation
- Contract: `cmd_<name>(args: argparse.Namespace) -> None`. Sweep of
  `app/commands/**`: 20 registry handlers in `app/commands/registry.py`
  all conform; the single deviation is
  `cmd_review_coverage(args, state, lang)` (`app/commands/review/coverage.py:314`),
  called from `app/commands/review/cmd.py:176` after `cmd_review` has loaded
  state/lang. It is an internal sub-dispatch, not a registry handler —
  renaming to `_render_review_coverage(args, state, lang)` (or folding
  load into it) removes the false signal that it's a second entry point.
  [INFERENCE] low risk either way; P3.

### P3-8. `WorkItem` marks `work_item_kind`/`issue_kind`/`origin` Required; legacy docs lack them
- `engine/contracts/issues.py:18-44`: `WorkItem(TypedDict)` (total=True)
  with `work_item_kind: str`, `issue_kind: str`, `origin: str` as Required,
  only later keys `NotRequired`. But `normalized_work_item_kind:199-218`
  reads `issue.get("work_item_kind", issue.get("issue_kind",""))` and
  infers when absent, and `ensure_work_item_semantics:221-232` *writes*
  both keys in-place — i.e. the runtime contract is "may be absent on
  load, backfilled on normalize", while the TypedDict says Required.
  `make_issue:90-106` also constructs the literal without those keys and
  relies on `ensure_work_item_semantics` before returning typed `Issue`.
  Persisted-shape discipline elsewhere is exemplary (`StateModel`
  `schema_types.py:141-179` uses `Required` only for `empty_state`-seeded
  keys with an explanatory docstring; `PlanModel` similarly), so this is
  an inconsistency, not a pattern. Frequency: `issue.get("work_item_kind",…)`
  appears in `engine/_state/schema.py:569,772` and
  `engine/_plan/triage/prompt.py:139` — tolerant readers compensating for
  the Required lie.
- Fix: mark the three `NotRequired` on `WorkItem` (post-normalize shape
  can keep a separate `Required` alias if wanted, mirroring
  `StatePayload`/`StateModel` split at `schema_types.py:86,133`).

### P3-9. `_plan/lifecycle` exemption is load-bearing in two app helpers
- Documented exemption (ARCHITECTURE.md §4, `_plan.lifecycle` direct
  import intended). Consumers: `app/commands/helpers/hermes.py:12`,
  `app/commands/helpers/transition_messages.py:9`. Both are L6→L4-phase
  derivation reads. No violation; noted because any future tightening of
  the facade ratchet (64 pinned `_plan` bypass pairs) must preserve these
  two or route them through `engine.plan_state`. [INFERENCE] P3/info.

---

## Explicitly checked and clean (do not re-flag)

- **Monkeypatch seams**: heuristic sweep (3,496 patch sites; 146 flagged
  "patched defining module while importers bind bare") was manually
  verified on the top clusters and they are correct: module-attribute
  access (`large_detector.detect_large_files`,
  `languages/_framework/commands/base.py:17-20,44`) makes patching
  `engine.detectors.large.detect_large_files` effective;
  `helpers.query.query_file_path` patches govern `write_query`/
  `load_query_result` in the same module (`helpers/query.py:51,56`) —
  the bare import in `scan/cmd.py:12` is a different call site, not the
  SUT. `queue_progress.plan_aware_queue_breakdown` patches govern the
  `reveal_*` functions in the same module (`queue_progress.py:472`).
  Remaining risk is the *documented* TS tuple seam
  (`DeadExportsResult`, exports.py:18-42: patched plain tuples read
  `status=None` as "no coverage to record", phases_basic.py:73) — fragile
  by design, already documented; covered under P2-2.
- **Duplication across command packages**: AST-hash sweep found **0**
  identical/normalized-duplicate function bodies across files in
  `app/commands/`; the only ≥4-file name collisions are `__init__`/
  `__call__`/`_apply` (mutator closures, different bodies). Generic
  plugins: 23 `generic_tool_lang` packages in 21 skeleton groups — data-driven
  tool tables differ, bodies are the documented one-call shape
  (`PACKAGE_INTERNALS.md` Plugin shape). No copy-paste finding.
- **Phase contract**: all 42 `phase_*` runners match
  `phase_<name>(path, lang) -> tuple[list[Issue], dict[str,int]]`
  (sole variance: `languages/r/phases_smells.py:14` annotates `list`
  unparameterized — cosmetic). No `phase_*` returns bare findings.
- **Facade identity**: `base/config/__init__.py` is 86 lines, pure facade,
  identity-pinned by `test_config_facade_split.py:30-38`. `zone.py` (51
  lines) → `zone_impl/` split is real and complete (mutate 401, show 181,
  operator_write 284, common 268 — all ≤500, per AGENTS.md:167 example).
- **TypedDict persisted shapes** (except P3-8): `StateModel`/`PlanModel`
  correctly use `total=False` + `Required` only for seeded keys;
  `DimensionScore:30-39` documents untrusted-input coercion. No ad-hoc
  persisted fields in command modules found (`ScanQueryPayload`,
  `app/commands/scan/contracts.py:10`, is a query-output payload, not
  persisted state — compliant).

## Top 5 (do first)

1. **P2-1** — Ratchet the 500-LOC rule tree-wide as shrink-only allowlist;
   split `engine/_state/schema.py` and `review/importing/parse.py` first.
2. **P2-2** — Fix `detect_*_result` naming: rename bandit/import-linter
   carriers (or add bare wrappers); resolve the TS dead-exports inversion
   in code or AGENTS.md.
3. **P2-3** — Delete (or test-pin) the 19 dead `__all__` exports; add a
   shrink-only count ratchet.
4. **P3-8** — `NotRequired` the three semantic keys on `WorkItem` to match
   the tolerant readers/backfill that already exist.
5. **P3-4+P3-6** — Mechanical hygiene batch: future-imports on the 16
   substantive modules; rename `render_workflow_table`→`format_workflow_table`.
