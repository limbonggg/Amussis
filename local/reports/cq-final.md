# CQ final sweep — report

Branch `fix/codequality-final-sweep` in `/home/viclatez/w10-cqfinal`, base
`8c78bab` (package-split tip). Four commits, one per item. No push.

| Commit | Item | Files | Diff |
|---|---|---:|---|
| `4170acb` | CQ3 dead-export deletion | 15 | +3 / −229 |
| `0513665` | CQ4 WorkItem typing | 1 | +22 / −3 |
| `8929374` | CQ2 naming (`_result`) | 26 | +117 / −117 |
| `92e90b2` | CQ5 import hygiene | 46 | +51 / −56 |

Counts below are before → after per item. Judgment calls are stated with
their evidence; anything not touched is listed as deferred, not claimed.

## CQ3 — dead-export deletion (census-driven)

The old census (evidence-quality-measurement §CQ3, on the pre-split tree)
named 20 internally-unused high-confidence rows totaling 208 defining LOC.
Per the assignment, the census was re-derived on this base first
(`cq3-census.py` retargeted at the worktree; script mechanics unchanged):

- Before: 288 target modules, 2,023 export rows, 1,228 defined-here,
  102 high-dead defined-here. Internal-loads split (AST load-context `Name`
  counts in the defining module): **19 rows with 0 internal loads,
  172 defining LOC**.
- After: 2,004 export rows, 1,209 defined-here, 83 high-dead defined-here
  (276 high-dead total = 83 defined-here + 193 surface re-export rows).
  The post-deletion census diff against the 19 deleted rows is exact,
  apart from one reclassification that the deletion itself caused:
  `REAL_REVIEW_MODES` moved high-dead → medium-test-only (its only
  production importer was the deleted `last_real_review_timestamp`; it
  has a test importer, `test_review_operator_attested_import.py`, so it
  was **not** deleted). The `plan_ops`/`plan_triage` reclassification
  hunks in the raw diff are ordering noise only.

Deleted (19): `DEFAULT_PATH`, `find_ts_files`, `find_js_and_jsx_files`,
`LOG_LEVEL_NAMES`, `indent_fenced_block`, `set_query_file`,
`cluster_allows_ephemeral_execution` (moved to
`_plan.operations.cluster.semantics`), `open_review_dimension_ids`,
`WORKFLOW_IDS`, `is_workflow_id` (moved to `_plan.schema.constants`),
`last_real_review_timestamp`, `sample_auto_clusters`,
`parse_value_check_decision_ledger`, `WorkQueueGroups`,
`default_display_names_map`, `PlanOutput`, `is_concern_finding`,
`is_non_objective_issue`, `is_triage_finding`. Each with its `__all__`
entry, plus two now-orphaned helpers that existed only for a deleted row
(the `REAL_REVIEW_MODES` import in triage/core, `_VALUE_LEDGER_RE` in
evidence_parsing). Every row was whole-word text-audited: the only
non-defining hits are `__all__` strings (defining file) and, for
`is_triage_finding`, two docstring mentions of the phrase in prose.

What happened to the other old-census rows (evidence for keeping them):

- `coverage_open_ids` / `find_cluster_for` / `plan_review_ids`: the
  `review_coverage` wrapper module no longer exists; the split dissolved
  the wrappers and the real definitions now live in
  `_plan.triage.snapshot`, where all three are **live-prod** (imported by
  app-layer triage commands and `plan_triage`). Deleting them would have
  broken production callers. Kept.
- `PlanPayload`: the definition moved to `contracts.plan_types` and is
  live-prod; only the `_plan.schema` re-export alias is unused. Kept as
  deliberate door surface (see facade rule below).

Facade-alias rule applied: aliases that exist because a facade re-exports
everything its owner defines are deliberate door surface, not dead code —
**kept** unless the defining row itself was deleted. No surface-only alias
was trimmed in this sweep (when uncertain: keep). Of the 276 remaining
high-dead rows, 193 are surface re-export aliases and 83 are defined-here
(internal-only rows whose deletion would break their own module, plus the
three cascade candidates below); none of the 276 was touched.

Cascade candidates (kept, deliberately): three exports became
internally-unused only *because* their sole caller/producer was deleted —
`get_default_path` (`base/discovery/paths.py`; its one internal load was
the deleted `DEFAULT_PATH = _PathProxy(get_default_path)`),
`AutoClusterSample` (`_plan/triage/observe_batches.py:63`; return type of
the deleted `sample_auto_clusters`), and `DecisionLedger`
(`_plan/triage/stages/evidence_parsing.py:76`; return type of the deleted
`parse_value_check_decision_ledger`). Verified post-deletion: 0 internal
loads and 0 external importers for all three. They were **internal-only**
before the deletion (1–3 internal loads), so they are not members of the
re-derived 19-row set — deleting them in CQ3 would exceed the census
evidence the assignment caps deletions at. They are follow-up deletion
candidates for a separate, re-censused change, not part of this sweep.
(The private `_VALUE_LEDGER_RE` helper, which served only the deleted
parser and was never exported, was removed with its function.)

## CQ4 — WorkItem typing

Location note: the packet names `contracts/state_types`, but `WorkItem`
itself is owned by `contracts/issues.py` (`state_types` imports it).
Audit was done against `validate_work_item`
(`engine/_state/schema.py:777`) and the normalizer
(`_normalize_work_item`, same file) plus the factory (`make_issue`).

Empirical split (run, not read): `make_issue` emits 16 keys; normalizing a
minimal item seeds 19 keys (adds the suppressed trio). The 5 keys still
absent — `resolution_kind`, `last_reopened_at`, `resolution_attestation`,
`lang`, `zone` — are exactly the already-`NotRequired` lifecycle stamps,
written only by their owning doors (reopen/resolution/scan-merge).

Verdict: the required/optional split was already honest — 16 required +
2 `NotRequired` + 6 `NotRequired` stamps, and `validate_work_item`
requires a subset of the required keys and never a `NotRequired` one.
No key was moved. The one real defect was in the factory: it annotated a
plain dict as `Issue` before `ensure_work_item_semantics` wrote the three
semantic keys, which isolated mypy correctly rejected (2 errors). Fixed
by building `dict[str, Any]` and casting after semantics are written
(identity at runtime). The class docstring now records the agreement
(factory seeds required keys; normalizer seeds the suppressed trio;
validator requires a subset). Isolated mypy on `issues.py`: 2 errors → 0.
Allowlist mypy stays green (it never checked this file — `issues.py` is
not in `[tool.mypy].files`, which is why the lie survived).

One runtime quirk worth recording: under `from __future__ import
annotations`, `WorkItem.__required_keys__` includes the `NotRequired`
keys at runtime (PEP 563 strips the wrapper before `TypedDict` sees it).
Mypy — the actual checker — honors `NotRequired` correctly; no runtime
code reads `__required_keys__` for this class.

## CQ2 — `detect_*` naming

Mechanical survey (AST) of all 106 production `detect_*` functions:
return annotation + return shapes per function. The documented contract
(AGENTS.md): bare `detect_*` returns findings only; `_result` suffix
carries status. Five unambiguous violations renamed (def + `__all__` +
every caller, test, and monkeypatch seam in the same commit; 26 files,
117+/117−, pure renames):

1. `detect_with_bandit` → `detect_with_bandit_result` — returns
   `BanditScanResult` (entries + files_scanned + typed status). Sibling
   precedent: `detect_with_ruff_smells_result`.
2. `detect_with_import_linter` → `detect_with_import_linter_result` —
   returns `ImportLinterResult`; its docstring states it never collapses
   outcomes into `None`.
3. `detect_ts_security` → `detect_ts_security_result` — returns
   `DetectorResult[dict]` population carrier (same shape as the already
   correct `detect_deprecated_result`).
4. `detect_logs` → `detect_logs_result` — same carrier.

Caveat on 3–5: `DetectorResult` is a *population* carrier
(`entries`/`population_kind`/`population_size`), not a run-status
carrier. The `_result` suffix is the closest-fit reading of the contract
(it returns its subject's carrier, per the `detect_deprecated_result`
precedent) — a future reader must not conflate population with status.
5. `detect_pattern_anomalies` (patterns/analysis) →
   `detect_pattern_anomalies_result` — same carrier. The same-named
   `phases_coupling.detect_pattern_anomalies` wrapper returns
   `tuple[list[Issue], int]` and correctly keeps the bare name; renaming
   the carrier removes the ambiguity instead of creating one.

Caller discovery: `lsp references` was attempted first; the configured
server is Ruff-only and does not implement references, and no pyright/
pylsp/jedi is installed. Callers were therefore enumerated by AST +
whole-word grep (counts recorded per rename) and verified by the test
suites below. Test-local helpers (`_detect_ts_security`, `_detect`) were
not renamed — they are private adapters, not detector contracts.

Deferred (reported, not touched):

- `detect_dead_exports` returns a `DeadExportsResult` tuple subclass
  carrying Knip status under a bare name. The class docstring documents
  this as deliberate (every caller unpacks two values; tests monkeypatch
  plain 2-tuples). Renaming to `_result` would collide with the existing
  `detect_dead_exports_result` (the refusal variant returning a reason
  tuple) — a genuine ambiguity. Left as is.
- `detect_with_jscpd` returns findings-or-`None` (no carrier type).
  Adding status would be a design change, not a rename. Left as is.
- ~60 `tuple[list, int]` detectors (findings + population count): that
  shape is the established bare-detector convention across engines and
  plugins, not a status carrier. Left as is.
- `detect_with_bandit_files` keeps its name: it forwards the carrier for
  already-discovered files; its name already distinguishes the input
  shape from the recursive entry point.

## CQ5 — import hygiene

Future-import audit (AST parse, not text): 135 of 1,019 production files
lacked `-from __future__ import annotations` before — 119 package
`__init__` files (mostly empty or pure re-export lists, no annotation
sites) and 16 non-`__init__` modules. Added to the 15 non-init modules
that carry annotations: `app/output/visualize.py`,
`engine/contracts/zones_data.py`, `languages/python/detectors/complexity.py`,
`languages/python/extractors.py`, `languages/rust/detectors/_shared.py`,
`languages/typescript/detectors/{exports,logs,props}.py`, the four TS
fixers (`if_chain`, `params`, `useeffect`, `vars`), and the root facades
`state.py` / `state_ops.py` / `state_scoring.py`. Skipped, deliberately:
`__main__.py` (executes `main()` at import; no annotations to defer) and
the 119 `__init__` files (no annotation sites; deferred annotations there
would change nothing and churn every facade diff). Also scrubbed one
stale `find_ts_files` mention in `source.py`'s module docstring (CQ3
deletion).

Dead imports (`ruff check --select F401`, production files only): 48
flagged across 27 files. 47 removed. The lesson of this item is that
"unused in this file" ≠ dead — four of the 48 were live passthroughs:

- `plan_reconcile.ReconcileResult` — monkeypatch seam for 12 scan tests.
  Restored as a redundant-alias import (`ReconcileResult as ReconcileResult`).
- `planning/helpers.CONFIDENCE_ORDER` — re-exported by `planning/__init__`
  (`__all__`) and imported by `app/commands/show/render.py`. Fixed by
  importing from the true owner `engine.confidence_order` in the package
  init; helpers passthrough deleted.
- `lifecycle/mode._set_lifecycle_phase` — imported by `sync/pipeline`.
  Fixed by importing from `lifecycle.refresh_markers` (owner).
- `lifecycle/mode._LEGACY_PHASE_TO_MODE` — imported by
  `tests/plan/test_refresh_lifecycle.py`. Fixed the same way. The other
  five deleted mode passthrough names were each grepped: no external
  importer exists for any of them.
- `rust/support_text` re-export block — `support.py` imports five names
  from `support_text` that it never uses locally. Restored as
  redundant-alias imports with `# noqa: F401`.

Left alone: test-file F401s (out of production scope; several are
deliberate import-for-patch seams) and `__init__` redundant-alias
re-exports in `base/config`, `_plan/persistence`,
`languages/python/detectors/dict_keys`, `languages/rust` (deliberate
door surface, same rule as CQ3). One CQ5-caught side effect to note:
removing the unused `NotRequired` imports in `coverage_types.py` and
`plan_types.py` is safe only because those files use `total=False`
(Ruff agrees they are unused under deferred annotations).

## Verification

All commands run in `/home/viclatez/w10-cqfinal` with the symlinked venv,
after the final commit (`92e90b2`):

- `make lint` — clean. `make arch` — 3 contracts kept. `make typecheck` —
  Success, 617 files. `make ci-contracts` — 22 passed.
- Arch instruments (`tools/arch/test_arch_boundaries.py`,
  `test_facade_state_scoring.py`, `test_filesize_ratchet.py`,
  `test_state_umbrella_ratchet.py`, `test_typecheck_ratchet.py`,
  `test_lifecycle_signals.py`) — 57 passed. No ratchet baseline needed
  changing: no facade bypass, size, umbrella, or typecheck entry moved.
- Broad sweep (`python -m pytest -q`) on final HEAD `92e90b2`:
  **13,500 passed, 20 skipped, 1 failed** (203s). History: the first
  full run (before the `ReconcileResult` restoration) showed 13,488
  passed / 13 failed — the 12 `plan_reconcile` failures were CQ5-caused
  (ruff had deleted a test-facing re-export; restored as a redundant
  alias in the amended CQ5 commit, 70/70 in those two files). The one
  remaining failure is the pre-existing baseline failure (verified on
  `8c78bab`)
  (`test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`,
  `test_scorecard.py:868`) — pillow-dependent rendering; reproduced
  identically on a clean `8c78bab` worktree during this sweep, so it is
  pre-existing red, not a sweep regression.
- Scoped suites per item: CQ3 — triage snapshot/queue-authority 56,
  state integrity/scalars 82; CQ4 — state integrity/scalars 82; CQ2 —
  bandit/TS contracts 109, external adapters + wrappers 205, patterns
  30; CQ5 — rust+state 363, lifecycle/show chains 401, refresh-lifecycle
  37, triage/TS 72.

## Residual risk / open items

- CQ3 cascade candidates `get_default_path`, `AutoClusterSample`, and
  `DecisionLedger` remain exported with zero callers (evidence above);
  deleting them needs a fresh census pass, deliberately not folded into
  this sweep.
- CQ2's `detect_dead_exports` bare-name carrier and `detect_with_jscpd`'s
  `None` collapse remain as documented deferrals above.
- 119 `__init__` files still lack the future import by choice (no
  annotation sites); if a future annotation lands in one, it will be
  evaluated eagerly — harmless today, worth knowing.
- Test-tree F401s (~42) were deliberately left; enabling F401 in the
  Ruff ratchet for tests is a separate, larger decision.
