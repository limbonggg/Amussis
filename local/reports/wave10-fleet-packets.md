# Wave-10 fleet packets (architect-prepared; spawn after consolidation merges)

Shared constraints for all: worktree on fix/<slice> off NEW main; never commit/push; ABSOLUTE paths for every file operation (edit/write resolve relative paths to main checkout); no internal vocabulary in artifacts; pins fail-pre/pass-post; ratchets only shrink; report to local/reports/w10-<slice>.md.

## Slice A4 — intelligence baseline doors (MODERATE)
Recon: intelligence/ carries a large grandfathered facade baseline; doors exist but unused.
Work: census which intelligence imports bypass doors (facade_lint baseline rows); repoint consumers to doors where the door covers the need; where it doesn't, extend the door honestly (not the bypass); shrink baseline with each repoint. Verify against the A1-added framework rule too.
Collision note: intelligence/review files were heavily touched by consolidation — rebase carefully.

## Slice A6 — hook_registry seam decision D-F (MODERATE)
Recon: dead public write door; single-hook reality.
Work: implement decision — either remove the dead public write door + document single-hook as the contract (preferred per audit), or complete the registry honestly. The seam budget in arch tests adjusts DOWN. Small, decisive.

## Slice A8 — framework upward reach (MODERATE)
Recon: L2 _framework reaches up to L4 policy; split files expose private sibling APIs.
Work: invert the dependency — policy knowledge moves to the L4 side via hook/injection, or the reaching code moves up honestly. One of the 27 pinned upward edges may shrink.

## Slice A9+CQ — duplicates + mechanical codequality (mixed)
CQ3 census COMPLETE (measurement worker): only 20 rows/208 LOC high-confidence internally-unused deletable in engine+base; 79 rows internal-only (NOT deletable); 116/133 surface rows are unused facade aliases not dead code. Execution is therefore SMALL and precise: the 20 rows + alias-hygiene decision on facade re-exports. Census script at local/reports/cq3-census.py; full tables in evidence-quality-measurement.md §CQ3.
A9: remaining duplicate definitions after the sync/dimensions clarification (it's a delegate, not a duplicate — verify the rest of the audit's list); CQ2 naming conventions sweep; CQ5 future-imports consistency; CQ4 WorkItem NotRequired typing.
Work: mechanical but broad — run LAST or in small chunks to avoid collision storms.

## Slice A5+A7 — narrow schema ports + intra-L4 cycles (LARGE)
A5: god schema modules → typed narrow ports; builds on engine/state_api precedent. A7: cycle-breaking beyond the rust fix — the intra-L4 cluster. Sequence together: port design first, then cycle resolution uses the ports.

## Slice CQ1 — 500-LOC ratchet
Add the filesize ratchet (new files >500 LOC fail; existing grandfathered baseline may only shrink). Mechanical test + baseline generation; the SHRINKING migrations belong to other slices.

## Wave-11 evidence quality (owner-consultation items marked)

### RV-P1-2 evidence selection bias
Per-dimension collectors or per-dimension priority reordering + reserved quota for representative/clean files; disclose shared-family warning when ≥3 dims share a collector. Measurement first: quantify how many dims share how much evidence on a real workspace (bractea corpus) before deciding the quota shape. NOT a taste decision — evidence numbers drive it.

### RV-P1-3 coverage honesty
(a) stale-expectation pairing warning when preserved expectation stamp ≠ current import; (b) truncated_tail shown separately so <100% ceiling explained; (c) optional --require-coverage gate for attested modes. Self-reported stays labeled self-reported — no fabricated proof.

### RV-P1-4 dimension catalog — OWNER DECISION REQUIRED before work
Evidence assembled: elegance trio + design_coherence = 53.7% of subjective pool; cross-dim duplicates survive merge (same-dimension gate); scorecard display collapses unweighted while pool weights — display ≠ headline math. Owner mandate D-A already chose: keep all 20 dimensions. Remaining executable without new input: cross-dimension dedup at import/merge (same-file-same-summary warn/reject + merge cross-dim dedup) + display/math coherence fix + versioning weight catalog. Weight rebalance goes to owner with the measurement.

## Slice W-SPAWN — shared Windows spawn helper (post-#37, HIGH priority)
Evidence: resolver now returns npx.CMD on Windows, but only jscpd_adapter wraps .cmd/.bat in the cmd.exe shim (`_windows_shim_command_line`). knip_adapter.py:248 spawns list-form with broad OSError catch; tool_runner.py:189 catches only FileNotFoundError/Timeout — WinError 193 propagates or silently degrades. typescript has no shim anywhere.
Work: lift the shim into a base-level spawn helper (single implementation, the verified raw-command-line shape), migrate every adapter spawn site (jscpd, knip, unused/tsc, tool_runner) to it. Pin: shim-applied-at-shared-seam tests + the Windows lane stays green. Pre-existing defect, documented in PR #37 as known-limitation if merged before this slice.

## Integration union arithmetic (pre-computed, verify at integration)
- hooks: MAX 27→25, hook_registry pin 3→1
- framework: removes _scoring.policy.core pin (1 edge) → net additional -1
- UNION TARGET: MAX_RUNTIME_UPWARD_EDGES = 24, hook_registry pin 1, policy.core pin absent
- intel: facade_baseline state 259→(lower), scoring 46→28 — regenerate with --write-baseline, never hand-merge numbers
- facade: adds framework rule (baseline 0)
- All four edit dev/ARCHITECTURE.md budget prose — union to final measured numbers AFTER merging all four, not per-branch values
