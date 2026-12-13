# E1 completion — evidence protection + contract_coherence scorer differentiation

Worktree /home/viclatez/w-e1, branch feat/e1-autonomous (packet said feat/e1-evidence-protection; assignment fixed feat/e1-autonomous — followed assignment). No push, no PR.

## Part 1 — protected evidence class

- New `protected_files_by_dimension(state)` in `prepare_batches_builders.py`: inverse of `dimension_to_detectors()` (detector -> subjective dimensions from `DetectorMeta.subjective_dimensions`), keyed in the batch keyspace. Open+reopened only (mirrors `_count_findings_for_dimensions`); files posix-normalized via `_normalize_file_path` (same spelling the collector pool uses).
- `attach_evidence_manifest(..., protected_by_dimension=None)`: after ranking, stable partition promotes protected pool members ahead of the quota cut (rank order preserved within each class). Protected files outside the pool never enter it. Overflow truncates in rank order; `evidence_files_truncated` stays pool-minus-emitted, truthful in all cases.
- Call site `prepare_holistic_batches.py:assemble_holistic_batches` computes the mapping once from `state` and passes it in.

### Deviation from packet (keyspace trap, verified)

The packet prescribed `get_dimension_for_detector(detector).name`. That returns mechanical scoring display names ({'Code quality','Security','File health','Duplication','Test health'} — verified live), whose intersection with batch dimension keys (type_safety, contract_coherence, …) is empty: the literal implementation would be dead in production while handcrafted unit tests passed. Implemented instead with the subjective registry already used by `_count_findings_for_dimensions` in the same module. Consequence, honestly stated: dimensions with no detector mapping (e.g. contract_coherence, low_level_elegance) get empty protected sets — protection-by-own-findings is available exactly where a detector->dimension link exists.

## Part 2 — contract_coherence scorer (`prepare_batches_ranking.py`)

Was `type_safety + 0.5*abstraction_fitness` (a blend of two siblings). Now own-signal first, borrowed term as tiebreak only:

- `errors.exception_hotspots`: 16 + count (broken error contracts)
- `abstractions.typed_dict_violations`: 12 + count (return lies about declared shape)
- `api_surface.definition_files`: +4 (module-level API surface ownership)
- `0.25 * abstraction_fitness` tiebreak

Payload inspection (prepare_* collectors): `ctx.api_surface` carries definition_files/public_functions/public_classes (python hook); `ctx.errors` carries strategy_by_directory + exception_hotspots (mechanical enrichment); `ctx.abstractions` carries the typed-dict signals. No getter-mutation or docstring-divergence signal exists in context today, so the scorer cannot weight what is not collected — noted as a collector gap, not papered over.

## Tests (all in amussis/tests/review/batch/test_batch_evidence.py, fail-pre verified by stashing the implementation)

- test_protected_low_rank_file_survives_quota_cut — protected last-ranked file emitted; unprotected control drops it; disclosure == pool-emitted.
- test_protected_file_outside_pool_is_not_injected — ghost protected file never appears; emitted ⊆ pool.
- test_no_protected_mapping_is_byte_identical_to_today — default vs {} byte-identical over the full 20-dimension assembly.
- test_protected_overflow_truncates_in_rank_order_with_disclosure — 30 protected vs quota 20: first 20 in rank order, truncated == 20.
- test_protected_files_by_dimension_uses_subjective_keyspace — open dict_keys -> type_safety; fixed ignored; reopened smells -> logic_clarity/design_coherence with backslash normalization; unknown detector ignored; None state -> {}.
- test_contract_coherence_ranks_contract_signal_first — synthetic ctx, abstraction signal and contract signal on different files: contract file first (pre: wrapper first, contract last).

Fail-pre: all 6 failed with implementation stashed (5 TypeError/AttributeError on the new API, 1 assertion on the old ranking). Pass-post: 29/29 in the file.

## Django re-measurement

Clone depth-1 to /tmp/django-e1, scan `django/` subtree (PYTHONPATH=<worktree>, AMUSSIS_ROOT=/tmp/djproj), prepare, recompute over the abstractions pool (124 files, quota 25):

- Packet protocol (prepare output sets): J(contract, abstraction) = 0.667 post-change, sets not identical (pre-change measured 1.000 by the packet on its protocol).
- Same-context recomputation (old vs new scorer): PRE 0.852 -> POST 0.667; J(new contract, type_safety) = 0.000.
- Caveat: this run's prepared context carries zero exception_hotspots and zero typed_dict_violations, so differentiation here is driven by the api_surface term and the reweighted tiebreak; the error-contract/typed-dict arms bind when those signals exist (pinned by the synthetic test).

## Gates

- make lint: pass. make arch (import-linter): pass (3 kept). make typecheck: pass (626 files).
- Arch ratchets (boundaries/facade/filesize/state-umbrella): 39 passed.
- Focused suites amussis/tests/review/ + amussis/tests/intelligence/: 1079 passed.
- Broad sweep: see final addendum below.

## Files changed

- amussis/intelligence/review/prepare_batches_builders.py
- amussis/intelligence/review/prepare_batches_ranking.py
- amussis/intelligence/review/prepare_holistic_batches.py
- amussis/tests/review/batch/test_batch_evidence.py

## Broad sweep addendum

Full suite: 13627 passed, 20 skipped, 2 failed.
- test_scorecard PIL/font wrap failure — pre-existing environmental, exempt per packet.
- test_mask_string_literals_throughput_beats_reference — timing-ratio flake; passes in isolation on the stashed (pre-change) tree and is unrelated to this diff (no masking code touched). Recorded, not chased.

## Review addendum (post-commit critique, verified and applied)

- Status trap: protection now uses the canonical filter (`canonical_issue_status(...) == Status.OPEN and not suppressed`) instead of copying the ("open","reopened") string check. A reopened item persists as "open"; a suppressed open row earns no protection. Pin: suppressed dict_keys row excluded, persisted-open smells row protected (fails against the pre-fix code: `src/e.py` wrongly protected).
- Hotspot shape: exception_hotspots entries carry `total` (per-smell counts folded in `_build_error_hotspots`), not `count`. Both `_score_contract_coherence` and `_score_error_consistency` now read `total` first (`count` fallback for synthetic contexts); the error_consistency term was latently dead on real data, now live.
- Differentiation: typed-dict arm demoted below type_safety's weight (full clone reproduced J=1.0 vs type_safety on a mixed pool) and the abstraction tiebreak dropped 0.25 -> 0.1. New pin `test_contract_coherence_evidence_differs_from_both_siblings` asserts J(contract, abstraction) < 1 and J(contract, type_safety) < 1 at quota on a three-group pool.
- Branch: feat/e1-autonomous per assignment (packet said feat/e1-evidence-protection); both bases were c9906e8. Recorded here per the critique.
- Focused suites after fixes: 1080 passed (review + intelligence); lint/typecheck clean; fail-pre verified for the suppressed pin.
