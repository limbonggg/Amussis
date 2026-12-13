# Amussis Master Development Plan — Convoy-Findings Execution

**Owner:** Senior Architect (main agent). **Executor:** worker convoys per wave.
**Basis:** 13 convoy lens reports (all read in full by architect) + bractea-v2 live-cycle findings.
**Mandate:** every finding is executed — nothing dropped. Items verified-sound are listed as such, not re-audited.
**Sources** (workers MUST read their referenced sections in full before designing):
`local://reports/convoy-{rustplugin,security,agentux,reviewsystem,testquality,queue,scoring,docsdrift,cli,performance,merge,architecture,codequality}.md` (session reports dir mirrors repo `local/reports/`).

---

## 0. Status: completed before this plan

- **Wave-5 (done, pending integration):** score-verified inversion fix + corrupt-assessment placeholder (SC-S2 partial/SC-S4), trust boundary hermes/transition operator-scope + full-packet elimination (SEC-S1, RV-P0-1 filesystem half), docs contract gate-passing examples (DOC-P0 ×2 + F-rigid-schema root), cluster completion sync (D-enrich + Q6-adjacent resolve-time transition).
- **Live validation:** bractea cycle 1+2 — scan→review→import→triage→execute chain works; blind re-review 74.5→81.5 mean; implementor endgame in progress.

## 1. Architect decision log (binding for all workers)

| # | Decision | Rationale |
|---|---|---|
| D-A | Elegance trio + design_coherence are **NOT collapsed** into one scored dimension. Owner mandate: 20 dimensions retained. Instead: enforce primary-dimension filing at import + cross-dimension duplicate detection in `review --merge` + document renormalization | RV-P1-4 |
| D-B | **De-force clippy pedantic/cargo/restriction groups.** Scored clippy detector runs project/default lint config. New zero-weight tier-4 backlog detector `clippy_pedantic` keeps visibility + per-lint clustering. `unwrap_used` in non-production zones exempt | R3/R6 — honest denominators beat inflated counts; bractea noise tail (~450 items) was policy noise |
| D-C | Subjective pool fraction scaled by assessed-weight share: `0.75 × assessed_weight/total_configured_weight`, remainder to mechanical | RV-P0-2 formula adopted verbatim |
| D-D | **Retire synthetic `subjective::*` ids from `queue_order`** — queue canonical state ids `subjective_review::.::*`; `show`/`resolve` accept both spellings during transition (normalize at input, no shim persistence) | UX-F1/F5/F13.7 structural fix |
| D-E | Auto-resolve of unreported holistic findings → **quarantine status** (new) + import outcome report; FIXED only behind `--resolve-missing` opt-in or full-sweep + coverage gate | RV-P0-3 |
| D-F | `hook_registry`: route all plugin registration through the public seam, ratchet it, fix scaffold template. Do not delete the seam | AR-A6 |
| D-G | Blind packet becomes **allowlist** transform; retrospective history moves to separate non-blind artifact; attested-external refused when retrospective payload present unless operator-attested | RV-P0-1 residual (filesystem half already fixed in wave-5) |
| D-H | `plan resolve subjective_review::.::*` must never print `Resolved:` unless state actually changed; review-item resolution path = re-review, refusal exit 3 with remedy | UX-F1 |
| D-I | Progression/durable-skip/auto-resolve semantics follow spec `dev/QUEUE_LIFECYCLE.md`; where code and spec conflict, code is fixed to spec, and spec is amended only via this log | Q-series |
| D-J | Cargo build-script execution: document in trust.md + preflight warning now; consent gate `AMUSSIS_TRUST_CARGO_BUILD` only if owner approves later (default: document, since cargo check equivalence is industry-standard) | SEC-S2 |
| D-K | Weight rebalance numbers deferred to owner review after measurement; cross-dim dedup first, then measure double-charge magnitude on bractea data | RV-P1-4 |

## 2. Complete execution inventory

### Wave 6 — Score & state correctness core (engine internals; sequential-in-parts, file-partitioned)

**W6a — Scoring math (owns `engine/_scoring/`, `base/scoring_constants.py`, `docs/scoring.md`):**
1. SC-S1 [HIGH]: synthesize denominators for verified-only debt (`state_integration_denominators.py:29,116`) — pin `fixed`-only → verified < 100.
2. SC-S2-residual: missing verified key falls back to **strict** (not lenient) + backfill in `_carried_forward_dimension` (wave-5 fixed lenient-fallback; verify against inversion paths A/B).
3. SC-S3: `compute_score_bundle` aggregates exclude/zero placeholder weights; fix empty-inventory 0.0 vs documented 100.0; remove in-place mutation surprise; update pinning test.
4. SC-S5: by-language aggregate averages channels over common subset (`by_language.py:177-200`).
5. SC-S6: document or fix confidence-exemption for loc-weighted test_coverage (decide: document — cheaper, defensible).
6. SC-S7: document partial-scan denominator monotone-max in scoring.md.
7. SC-S8: refuse `score_key="verified_strict_score"` in `compute_score_impact` until verified detector payloads exist.
8. SC-S9: document partial-pool renormalization explicitly ("weights apply among assessed dimensions") — superseded partially by D-C implementation; reconcile both.

**W6b — State merge correctness (owns `engine/_state/merge*.py`, `resolution.py`, `scope.py`):**
1. MRG-M2 [HIGH]: implement or remove dead `reattribute_auto_resolved`; stop attested-FIXED downgrade of verified auto_resolved (preserve verified kind/evidence on reattribution).
2. MRG-M1: intersect clean-zero carryover with current-scan evidence; pin label-fallback case.
3. MRG-M3: narrow `--force-resolve` help text or implement clean-zero admission semantics (choose: narrow text + document).
4. MRG-M4: carry import-only exemption into second exclusion guard; clear `suppressed` on scan_excluded stamp + attestation chain.
5. MRG-M5: unify scope predicate `file == "."` between merge/scoring; lang-less records processed once (assign owning lang or skip with note).
6. MRG-M6: stop clobbering wontfix operator note; make corroboration visible (extend `_ATTESTED_STATUSES` handling or document).
7. MRG-M7: legacy backfill must not manufacture VERIFIED kinds from free-text notes without evidence cross-check — gate behind scan evidence.
8. MRG-M10: align `apply_semantic_corrections` scope test (`None`/`""` = full).
9. MRG-M8/M9: document partial-potentials growth + mixed-origin detector wall behavior; M9 scan-origin concern resolution path design (with queue worker input).

**W6c — Queue authority (owns `engine/_plan/operations/`, `sync/`, `schema/normalize.py`, `step_completion.py`):**
1. Q1 [MAJOR]: suppress log-replay resurrection for superseded/skipped IDs (write system `cluster_remove` at scan strip paths) — reconcile idempotent.
2. Q2 [MAJOR]: autofix routes through living-plan resolve path (or corroboration-only + loud warning). Choose: route through resolve path with actor=autofix.
3. Q3 [MAJOR]: `add_to_cluster` guards skipped; validation failure unreachable by construction.
4. Q4 [MAJOR]: `move_items` must not un-skip protected/durable skips; route through unskip semantics or refuse; demote `promoted_ids` on reorder-bottom.
5. Q5 [MAJOR]: re-skip refuses durable downgrade without explicit `--downgrade` force; `_supersede_id` honors durable skip.
6. Q6: unify resolved-status sets resolve-vs-scan (false_positive in scan set); handle absent-member completion consistently.
7. Q7: frozen triage scope — corrupt scope fails closed (ProtectedIdsCorrupt-style); unify empty/missing semantics; no overwrite-on-restart mid-run.
8. Q8: deferred members block step auto-completion (match docstring); suffix-match tightened or removed; legacy detail={} handling unified.
9. Q9: cluster add/merge guards `done` clusters (reactivate instead); focus case-normalized; no focus-hijack on partial resolve.
10. Q10: review-import prune writes superseded record + origin capture + execution_status update; respects durable skip.
11. Q11: user-modified cluster membership eviction protection; user_modified set by add/merge/reorder too.
12. Q12-Q17: phase cleanup prunes promoted_ids/focus; reconcile ordering reactivation in same scan as resurface; frozen-scope protected divergence in denominators; move_items duplicate guard.

**W6d — Review import & scoring policy (owns `intelligence/review/importing/`, `coverage.py`, `policy.py`, `holistic*.py`):**
1. RV-P0-2: coverage-scaled subjective fraction per D-C + monotone pin.
2. RV-P0-3: quarantine auto-resolve per D-E + per-dimension coverage/full-sweep gate + import outcome lists resolved/quarantined IDs.
3. RV-P0-4: provisional expiry `scan_count+2` or skip followup-scan expiry + exclude `provisional_override` from `_assessed_dimension_keys`; pin both directions.
4. RV-P1-1: normalize `str → [str]` for evidence/related_files at parse boundary with coverage warning (kills F-import-evidence class).
5. RV-P1-5: reset_on_scan flag governs existing keys as documented; surface stale-weighted share in output.
6. RV-P2-1: enforce judgment presence for trusted/attested; wire high-score note check; threshold inclusivity defined.
7. RV-P2-2: wire session-baseline drift guard into attested import or delete dead coordinator code (choose: wire — it is the designed control); unify packet identity SHA-everywhere.
8. RV-P2-3: persist per-dimension prev_score/delta on import; surface in outcome diff.
9. RV-P2-4: document identity stability (identifier=identity); replace positive-prefix heuristic with explicit kind field.
10. RV-P2-5: sweep-batch duplicate warning; personas by dimension family or drop.
11. SEC-S5: record coverage binding strength (`packet_binding: hmac|sha_only|none`) on persisted entries + surface in `--coverage` JSON.

**W6e — Blind integrity residual (owns `intelligence/review/blind_packet.py`, `packet/build.py`, prepare):**
1. D-G allowlist rebuild + nested-anchor regression test (seed score-bearing values under every nested key).
2. Retrospective payload separation + attested-external refusal when contaminated.
3. UX-F13.6-adjacent: prepare warning gains operator-attested recovery clause (docs already fixed in wave-5 — verify).

### Wave 7 — Rust plugin overhaul + performance (owns `languages/rust/` + `engine/detectors/dupes.py` + prefetch)

Sequential sub-streams inside one worker lineage (same files), or two workers: W7a parser/tooling, W7b detectors/coverage, W7c perf.

**W7a — tool transport & identity:**
1. R3: namespace partition clippy/cargo/rustdoc per §2 fix direction.
2. R1: stable per-diagnostic ids `{code}@{line}:{column}`+digest — fix in shared `tool_factories.py` (blast radius go/cxx/kotlin: regression-run their plugin tests).
3. R2: per-code `detail.kind` for rustc warnings.
4. R5: no-enclosing-manifest → reduced coverage honesty.
5. R6/D-B: de-forced lint groups + `clippy_pedantic` backlog detector (tier 4, zero weight) + registry meta.
6. R8-R11: dedup key structured fields; isinstance guard on code; spanless pseudo-entry with manifest attribution; primary-span-with-file pick.
7. R12: feature-union-only classification via second-chance default-features run (detail flag, lower tier).
8. R13-R16: rustdoc ancestor containment fix; timeout knob coherence; multi-failure attribution; join-root invariant assert.
9. R17-R20: workspace reattribution member-scan fix; unknown-package fallback to root manifest; slug includes package; extend `_WORKSPACE_DEDUP_LINTS` or structured generic dedup.

**W7b — detectors & coverage honesty:**
1. R31 [largest]: owner-promotion crate-root exclusion on declared-sibling path.
2. R32: TEST_FUNCTION_RE async/rstest/test_case attrs.
3. R33/R34: mask `has_inline_tests`; tighten `is_runtime_entrypoint` (drop content fallback).
4. R35/R36/R37: `_expand_use_tree` alias-inside-brace fix; crate-root fallback justify or match dep-graph; `#[path]` fallback removal.
5. R21-R25: extractor lifetime-aware char helper reuse; param split depth-aware; document short-function contract; masked block readers; delimiter-aware attribute walker.
6. R26/R27/R28/R29: future_proofing → backlog-tier or publishable+versioned gate; error_boundary rescope/rename; thread_safety member-crate tests corpus; feature_hygiene dead-path fix + string masking (autofix-amplified — priority).
7. R7: restriction-lint exemption to non-PRODUCTION zones; cfg(test) fn helpers.
8. R4/R38: cargo_error tier consistency; timeout docs + plugin README wave-4 update.

**W7c — performance (owns rust perf + engine dupes):**
1. PERF-P0-2: rust detectors through scan text cache + stripped companion (~4-5s at 68k).
2. PERF-P0-1: dep-graph hoist alias index; strip once per file (1.5s→0.4s).
3. PERF-P0-3: dupes bucketed prefilter + visible truncation + cold/warm variance note.
4. PERF-P1-1: cargo trio prefetch futures.
5. PERF-P1-2: single-pass tree-sitter walk (only if post-#1-2 profiling justifies).

### Wave 8 — Agent UX, CLI contract, docs (owns `app/commands/`, `cli.py`, `base/output/`, docs)

**W8a — structural UX fixes:**
1. D-D implementation: canonical ids in queue (touches `_plan` sync + `next`/`show`/`resolve`/`backlog`) — sequence AFTER wave-6c lands.
2. UX-F2: focus in guard remedy + cluster cards + SKILL Phase 3.
3. UX-F3: unify force-resolve bypass contract across gates.
4. UX-F4: `--stage-prompt-output-only` CLI flag + fix printed reference (stage+confirm two-step).
5. UX-F6: resolve JSON document; review modes honor-or-refuse `--format json`; **narrative config pass-through** (target 85-vs-95 divergence); `status --json` target field.
6. UX-F7: INSTRUCTIONS header rename consistency; stdout minimal pointer unconditional.
7. UX-F8: import error teaches array shape.
8. UX-F9: commit-log record empty → exit 3 + remedy ordering.
9. UX-F10: strategize dimension-name validation.
10. UX-F11: requirements text matches enforcement (ledger heading check or rewording).
11. UX-F12: dev workflow blocker messages; focus reclassification; cli.md JSON row.
12. UX-F13: resolve alias/did-you-mean; AMUSSIS_ROOT documented; force-rescan hatch documented; id keyspace normalization.

**W8b — CLI contract (owns `cli.py`, `base/output/`, exception_sets):**
1. CLI-C1 [P0]: funnel BrokenPipe/ENOSPC handling — one stderr line, exit 1, no traceback.
2. CLI-C2 [P0]: LockTimeoutError re-raise before `except OSError` everywhere (audit all sites).
3. CLI-C12 [P1]: guard emit_error/emit_warning against dead stderr; taxonomy exit preserved.
4. CLI-C3 [P1]: status --json handler-time refusals emit envelope.
5. CLI-C4 [P1]: machine `code` derives from exit_code in `CommandError.__init__`.
6. CLI-C5-C11: prepare no-files exit 2; argparse JSON exception documented; bare-invocation consistency; colorize stream fixes; review --format scoping; guardrail stream discipline; dev workflow funnel.

**W8c — security hardening remainder:**
1. SEC-S2/D-J: trust.md + preflight warning for build.rs/proc-macro crates.
2. SEC-S3: route all bare tool resolution through `resolve_tool_path`; pin/drop npx --yes jscpd fallback.
3. SEC-S4: progression write door O_NOFOLLOW + symlink refusals hoisted into append_progression_event; fsync after append.
4. DOC-residual: cli.md query.json correction; trust.md config-set refusals complete list; operator-attested×allow-partial conflict; zone script attest line; install fallback `[full]`; remaining P2 rows.

### Wave 9 — Test infrastructure hermeticity (owns `amussis/conftest.py`, `tests/_hermetic_state.py`, `test_test_integrity.py`, skip manifest, `tools/arch/`)

1. TQ-H1 [HIGH]: subprocess child guard — env marker + posix_spawn audit hook failure mode.
2. TQ-H2: hardlink src check both ends.
3. TQ-H3: fd-registry for int truncate/os.write channel (or document accepted residual precisely).
4. TQ-H4: ContextVar sandbox pointer + executor join fixture.
5. TQ-H5: wheel fallback loud failure or ship helper in wheel.
6. TQ-M1 [HIGH]: scan helper-function asserts (fix live violation `test_command_package_entrypoints_direct.py:35`).
7. TQ-M2 [HIGH]: aliased pytest skip spellings + globals() pytestmark writes.
8. TQ-M3: zero-assertion tests refused; attribute-form callable asserts; unittest-style scan.
9. TQ-M4/M5: per-file SyntaxError graceful; dotted-path orphan reachability.
10. TQ-S1/S2/S3/S4: module-entry blanket coverage reverse-check; command probe full-string allowlist; param-sibling excuse recording; contradictory-condition loader guard.
11. TQ-R1: mypy ratchet subprocess reduction + new-package visibility assertion.
12. TQ-R2: facade ratchet importlib string-literal rule.
13. TQ-C1-residual: enrich-scope stale-active shape pin (wave-5 fixed transition; pin enririch scoping) + C2 precedence matrix row + C4 registry-reset fixtures.

### Wave 10 — Architecture structural (LAST — touches everything; after functional waves land)

1. AR-A3: state.py importer-count ratchet + migrate 87 importers door-by-door.
2. AR-A2: collapse review_coverage↔plan_triage loop; split `_plan` subdomains.
3. AR-A1: facade honesty — real public names in completion_decisions; registry_state accessor functions; framework facade-ratchet rule.
4. AR-A4: intelligence door-swap (~95 pinned pairs → state_io/state_ops/framework).
5. AR-A6/D-F: hook seam implementation.
6. AR-A5: types/behavior split for `_plan` schema; narrow read ports.
7. AR-A7: recompute_stats single home; utc_now from contracts.
8. AR-A8: invert registration→policy direction.
9. AR-A9: issue_semantics codemod.
10. CQ1: 500-LOC ratchet tree-wide + split schema.py/parse.py.
11. CQ2: detect_*_result naming conformance.
12. CQ3: dead export deletion (worker re-derives full list mechanically — transcript enumeration lost).
13. CQ4/CQ5: WorkItem NotRequired alignment; future imports + format_workflow_table rename.

### Wave 11 — Review evidence quality (post-wave-6d, same files stabilized first)

1. RV-P1-2: per-dimension collectors or priority reordering + reserved clean-file quota; disclose collector overlap.
2. RV-P1-3: stale-expectation pairing warning; truncated_tail display; optional `--require-coverage` gate.
3. RV-P1-4/D-A: cross-dimension dedup in merge + primary-dimension enforcement at import; measure double-charge on bractea data → owner weight review.

---

## 3. Wave sequencing & dependency rationale

```
wave-5 integration (NOW)
   └─ wave-6a..6e parallel-ish (file-partitioned; 6c before 6d-P0-3 integration points)
        └─ wave-7 (rust; independent of 6, CAN parallel with 6 — disjoint files)
        └─ wave-9 (tests; independent — CAN parallel)
        └─ wave-8a D-D AFTER 6c (queue semantics stable first); rest of 8 parallel
             └─ wave-10 (structural; after all functional — minimizes rebase)
                  └─ wave-11 (evidence quality; owner measurement gate)
```

Parallelization plan: wave-6 (4 workers file-partitioned) + wave-7 (2 workers) + wave-9 (1 worker) can run concurrently — disjoint ownership. Wave-8 follows 6c. Wave-10 strictly last.

## 4. Worker packet contract (every worker)

- Read referenced report sections IN FULL before designing; quote mechanism evidence in the fix plan.
- Regression pins fail-pre/pass-post with demonstrated evidence (run pre-fix capture first).
- Worktree isolation (`/home/viclatez/w<N>-<slug>`), branch `fix/<slug>`, do NOT commit/push — architect integrates.
- Gates: `make lint typecheck arch ci-contracts` + scoped tests + broad-sweep `pytest -q` once at end.
- CHANGELOG `[Unreleased]` entry in correct section; docs sync when `docs/` touched (SKILL_VERSION discipline).
- Sentinel advisor review round mandatory before reporting done.
- No scope creep: findings outside packet are reported, not fixed.

## 5. Risks / owner-decision items

- **Catalog weights** (RV-P1-4): after cross-dim dedup + measurement, owner reviews weight table. Architect recommends keeping current weights unless double-charge measurement shows >10% pool distortion post-dedup.
- **Consent gate for cargo build** (SEC-S2/D-J): default document-only; owner may want hard gate.
- **Hook seam** (D-F): if routing-through proves breaking for user plugins, fall back to delete-and-document.
- **D-D id migration**: existing user plans carry synthetic ids; migration normalizes on load (one-way, documented in CHANGELOG as breaking for scripted id references).

## 6. Verification standard for the whole program

Every wave PR: CI green + Kilo review handled per owner rules (all channels read, evidence-based replies, no blind obedience). Final acceptance: fresh-agent end-to-end cycle re-run (new implementor, fresh fixture) validating F1/F2/F4/F5 classes are dead, plus bractea strict score re-measured for denominator honesty regression.

## 7. Field findings from the completed bractea live validation (2026-12-12, verified firsthand by architect)

Validation outcome: 2 full cycles, 15 commits, 910 tests green throughout, blind re-review mean 74.5→81.5 across 20 dimensions, 134+86 findings executed. Product works end-to-end as guided execution machine — but score integrity breaks at the cycle boundary.

| ID | Severity | Finding | Wave assignment |
|---|---|---|---|
| D-reset | CRITICAL | Force-rescan reverts subjective pool to pre-import values; cycle-2 trusted-import improvement absent from durable state (all 20 assessments verified carrying cycle-1 timestamps). Compounding trap: queue never empties (next-cycle subjective items refill), so the non-forced path is unreachable and operators are funneled into the score-destroying override at exactly the cycle boundary | ReviewImportWorker (P0-4/P1-5 scope, evidence forwarded) + queue-refill interaction noted to QueueAuthorityWorker |
| D-detector | CRITICAL-validated | forced `-W clippy::cargo` voids justified manifest suppressions end-to-end: implementor scoped-allow with cargo-tree evidence was reopened by rescan; only wontfix is detector-effective (strict penalty for correct judgment). Predicted in rustplugin §3, confirmed live | RustToolingWorker (D-B scope, evidence forwarded) |
| D-loop (Q18) | MAJOR | `plan backlog` reopens already-resolved ids; each disposition round respawns a full 7-stage mini-triage; unrelated resolves queue-blocked behind it | QueueAuthorityWorker (forwarded as Q18) |
| D-temporality | minor | review import temporal labels confuse ("still open" for fixed items until rescan reconciliation) | wave-8 AgentUX follow-up |
| D-score-staleness | design-costly | strict frozen at plan-start mid-cycle; post-cycle rescan moves +0.1 despite 134 fixes because subjective carries stale — honest but demoralizing; needs narrative/messaging treatment, not math change | wave-8 narrative pass |
| D-mechanical | structural | ~840 mechanical findings never scheduled by default workflow; objective pool stagnant (86.4→86.2) — validated by design decision D-B (backlog detector) + auto-cluster promotion path needing end-to-end test | wave-7 + wave-6 queue promotion path |
| positive | — | blind-packet HMAC provenance, honest deflationary reviews (auth reviewer downgraded own severities after scope verification), dev workflow observability accurate, commit-log/reorder/skip mechanics reliable | — |

Cycle-2 blind re-review per-dimension deltas (for wave-11 measurement baseline): auth 55→82, cross 63→72, error 63→68, mid 66→72, high 70→70, naming 82→88, abstraction 79→80, dependency 84→88, low 74→82, test 83→87, api 70→85, ai_debt 78→78, incomplete 70→88, package 76→85, init 80→88, design 78→79, contract 88→85, convention 80→82, logic 88→84, type 74→82.

## 8. Architect addendum during execution (2026-12-12)

- **F2 correction (verified live by AgentUXWorker):** convoy-agentux's claim that `plan focus` bypasses the queue-order guard is FALSE in current code — focus scopes display only; the guard still blocks. Consequence: the 108-blocks/cycle friction has NO in-product escape besides reorder-to-top rituals. **Architect decision D-L:** implement focused-cluster guard relaxation — with `active_cluster` set, members of the focused cluster may resolve in any order (focus is an explicit operator scoping act, consistent with completion authority). Assigned as wave-8 follow-up touching `resolve/queue_guard.py` semantics — execute AFTER QueueAuthorityWorker lands to avoid semantic conflict. Pin: focused member non-head resolves clean; unfocused still blocked.
- AgentUXWorker otherwise complete (SKILL v35): F3 unified bypass predicate + end-to-end live-verified, F9/F10/F12 corrected scope, F4/F7/F8/F11/F13 done. SKILL_VERSION collision risk with ReviewImportWorker noted for integration.

## 9. Execution-time architect decisions (round 2)

- **D-M: `rust_future_proofing` final disposition.** publishable+versioned gate (landed by RustDetectorWorker) is THE fix — the detector keeps tier-3 scoring for genuinely versioned publishable crates. NOT zero-weighted: unlike clippy pedantic (style lint set nobody adopted), future-proofing is a deliberate product policy signal; with private/unversioned crates excluded the noise class collapses. Zero-weight remains available if field noise persists.
- **D-N: perf iteration split.** RustDetectorWorker landed graph-only ~65% win; aggregate masked-view cost ate the rest. Follow-up item P-follow-1: scan-scoped masked/stripped companion cache (the original PERF-P0-2 design — masked views cached per file, not recomputed per detector) owned by a dedicated perf iteration after integration settles; target validated at 5k-file bench.
- **D-O: §9.3 TS short-body extraction** — shared tree-sitter extractor dropping <3-line bodies is a framework-level decision affecting all languages; deferred to wave-10 structural (framework seam), documented.
- **D-P: M1 scan-side plumbing owner** — workflow_reporting.py → MergeScanOptions activation + `test_label_fallback_crash_path_remains_open_pending_scan_plumbing` pin: assigned to the wave-6 integration follow-up batch (post-merge), explicit owner: next StateMerge lineage worker.

## 10. Execution status checkpoint (2026-12-12 ~11:15Z)

**Landed in integration branch `fix/codebase-correctness-hardening` (PR #37, CI repair in flight):**
all 12 original convoy slices (scoring, statemerge, queue, review-import, rust×2, perf, cli, agentux, security, hermeticity, harness-removal) + D-L focus relaxation + artifact hygiene pass. 11,651-passed broad sweep pre-CI-failures; CI red classes under repair centrally (facade fixed+baseline shrunk 272→261; WindowsPath/spawn-guard/dead-stderr owned by CIRedRepairWorker).

**Wave-5**: PR #36 MERGED to main 10:19Z. Branch protection now ENFORCED on main (8 required contexts, no force-push; deliberate deviation: no approval requirement — solo+agent workflow, owner informed).

**In flight**: CIRedRepairWorker (red-base repair, main checkout), CICD branch committed awaiting PR (off green tip), EngineResidual+NarrativeTemporality PARKED awaiting green base.

**Architect decisions since §9**: D-Q: F5 keep-both suites (board is Windows-bound — demotion saves zero wall-clock, loses zero-dep proof; audit's own numbers refute the benefit). F6 implemented: tests-py313 non-required lane. CodeQL default-setup activated via API; custom workflow rides the CICD branch — disable default setup once custom proves green (integration checklist).

**Remaining waves**: residuals (D-D/D-P/D-N, N1/N2) → wave-10 structural (A1-A10+CQ1-5) → wave-11 evidence quality → closing. Nothing descoped.

### Addendum — CodeQL first harvest (11:55Z)

Scanning went live during integration; the consolidation branch carries 8 high-severity alerts (0 on main baseline — introduced by the new hardening/logging surfaces or newly-visible code paths). First-pass triage: the clear-text-logging family in `base/log_fallbacks.py`/`base/output/fallbacks.py` matches the classic false-positive pattern (debug-level exception logging in infrastructure guards), but each alert needs individual evaluation; the URL-substring pair lives in tests. Scheduled as a triage slice before closing; non-blocking for merges since CodeQL is non-required per policy. The harvest itself validates the audit's F2 resurrection argument.

### Addendum — integration milestones (12:50-13:05Z)

- **PR #38 (CICD) MERGED to main** @2875046: SHA-pins, frozen closure incl. Windows transitives (Kilo catch), dependabot live (already firing), tests-py313 lane green, observability. Custom CodeQL workflow proven end-to-end after default-setup disabled — the SARIF-conflict diagnosis confirmed verbatim. Kilo roast round: 7 findings evaluated, 6 fixed/clarified with evidence, public technical replies posted on all threads.
- Consolidation merged main forward (union CHANGELOG); integration additions since the first push: CodeQL-triage security fixes, shim umbrella ratchet (81→25), narrative temporality surfaces, Windows conformance + two real cross-platform production bugs fixed (jscpd spawn, spawn-guard executable=None), quarantined scoring charge, repair-notice pin alignment.
- **EngineResidual CHANGELOG leak lesson**: edit/write tools resolve relative paths against the main checkout — all worker packets now carry the absolute-path mandate; leak reverted.
- Preflight decision: option A scoped treated-as-clear for canonical-stale+provisional-pending rescan; broader subjective-gating question deferred to owner direction.

---

## Checkpoint 2026-12-12 ~17:00Z — integration cascade complete

**Main @8ec9279.** Seven PRs merged in one day: #36, #37 (konsolidasi penuh), #38 (CI/CD), #40 (batch fasad), #41 (spawn helper), #42 (filesize ratchet), #43 (narrow ports), #45 (docs coherence). Verified on main: 13,023 tests pass py311, zero real failures; state bypass 14/272 original; upward edges pinned 5; cross-layer static cycles 0.

**In flight**: package split (A2) — the last big structural slice, worker at ~80% fighting a facade-reroute SCC regression with correct instincts. **Queued**: CQ final sweep (packet at local/reports/cq-final-packet.md; CQ3 census already complete — only 208 LOC genuinely deletable). **Closing**: laporan-final-owner.md ~90% written; readiness v2 finalized; inventory rewritten per-row.

**Operational facts**: Kilo review service non-functional for this repo all day (queued indefinitely) — review coverage came from the lens program + integrity review + machine ratchets. Dependabot version updates + vulnerability alerts + automated security fixes all enabled. CodeQL custom-only with zero open alerts. Owner directive enforced: zero internal vocabulary in pushed artifacts (branch renamed mid-PR once for compliance).
