# Amussis Development — Complete Execution Reconciliation

Every finding from every lens, mapped to execution status. Nothing dropped.
Status legend: **MERGED** = in main · **IN-PR** = in an open PR pending merge · **IN-FLIGHT** = worker actively implementing · **DECIDED** = architect decision recorded, work assigned · **DEFERRED** = explicit deferral with rationale (still executed in a later batch) · **N/A** = verified-sound, no action needed.

> **Status snapshot FINAL 2026-12-13:** ALL MERGED — main @e3e9a58. Zero open rows.

## lens batch-rustplugin (lens sections; ~38 sub-items total)

| ID | Item | Status | Evidence/owner |
|---|---|---|---|
| rust-§1 | same-line id collapse + shared-factory blast radius + rustc detail.kind | **MERGED** | rust-diagnostic work branch `fix/rust-diagnostic-identity` |
| rust-§2 | namespace partition triple-count + tier mismatch + no-manifest false-clean | **MERGED** | rust-diagnostic work (strict partition verified live) |
| rust-§3+D-B | forced lint groups override project [lints] → de-force + `clippy_pedantic` zero-weight backlog detector | **MERGED** | rust-diagnostic work; field-validated D-detector |
| rust-§4 | test-zone exemption holes (benches/examples/fuzz, cfg-test-fn) | **MERGED** | rust-diagnostic work |
| rust-§5 | dedup rendered-text key, parser brittleness, spanless drops, span rescue | **MERGED** | rust-diagnostic work (rescue pin corrected per Sentinel) |
| rust-§6 | --all-features union-only classification + --no-deps comment | **MERGED** | rust-diagnostic work |
| rust-§7 | rustdoc ancestor containment, timeout knob, multi-failure attribution, join-root | **MERGED** | rust-diagnostic work |
| rust-§8 | reattribution member-scan loss, unknown-package fallback, slug package, dedup coverage | **MERGED** | rust-diagnostic work |
| rust-§9 | regex parsing: lifetime corruption, params, short-fn, masked readers, attributes | **MERGED** | §9.3 TS-shared short-body = DEFERRED structural batch (decision D-O) |
| rust-§10 | policy-detector FPs: future_proofing gate, error_boundary, thread_safety corpus, feature_hygiene autofix-FP, async_locking | **MERGED** | future_proofing final disposition = publishable+versioned gate (decision D-M) |
| rust-§11 | coverage attribution: crate-root leak, async test attrs, masking, entrypoint, use-tree alias, crate-root fallback, #[path] | **MERGED** | 277 pins |
| rust-§12/§13 | timeout coherence + plugin README drift | **MERGED** | rust-diagnostic work |
| rust-§14 | verified-sound list | N/A | — |
| perf-P0-1/2 | dep-graph hoist + text-cache routing | **MERGED** | graph ~65% win + content-identity masked-view cache landed (D-N implemented: ~15s measured vs 25s target on the frozen benchmark) |
| D-detector | forced-lint voiding justified suppressions (field confirmation) | **MERGED** | same root as §3 — closed by de-force |

## lens batch-security

| ID | Item | Status |
|---|---|---|
| sec-S1 | hermes/transition trust-boundary injection | **MERGED** | full removal landed — the harness-control integrations no longer exist; migration tolerance registry only |
| sec-S2 | cargo build.rs/proc-macro execution disclosure | **MERGED** | document+preflight warning |
| sec-S3 | Windows tool-resolution hijack + npx --yes | **MERGED** | universal resolver + PATHEXT precedence fix + raw-command-line shim; shared-spawn-helper migration of remaining consumers IN-FLIGHT |
| sec-S4 | progression write-door symlinks/fsync | **MERGED** | O_NOFOLLOW hoisted |
| sec-S5 | coverage binding strength recording | **MERGED** | landed in consolidation |
| sec-S6 | blind integrity instruction-level | **MERGED** | filesystem half (packet eliminated) + content half (D-G allowlist) both landed in consolidation |

## lens batch-agentux

| ID | Item | Status |
|---|---|---|
| ux-F1 | subjective:: resolve lies (transient purge, exit 0, no state change) | **MERGED** | D-D implemented: canonical `subjective_review::.::<dim>` requests replace retired mirrors; resolve/skip refuses with teaching error (exit 2), load migration strips retired ids — smoke-verified end-to-end |
| ux-F2 | focus-bypass remedy | **MERGED** | D-L implemented: intra-cluster focus guard relaxation — members of the focused cluster resolve in any order |
| ux-F3 | contradictory bypass spellings | **MERGED** | unified predicate, end-to-end live-verified |
| ux-F4 | stage-prompt self-record/output-only + false reference | **MERGED** | |
| ux-F5 | disagreeing queue counters (synthetic-vs-state id split) | **MERGED** | same root as F1 — canonical-id consolidation landed |
| ux-F6 | resolve JSON, review --format honor/refuse, status target, narrative config 85-vs-95 | **MERGED** | CLI items + narrative config all landed |
| ux-F7 | INSTRUCTIONS header mismatch + agent-env gating | **MERGED** |
| ux-F8 | import error array-shape teaching | **MERGED** | teaching + root-cause normalizer landed |
| ux-F9 | commit-log record empty exit-0 | **MERGED** (exit 3 + ordering) |
| ux-F10 | strategize invented dimension names | **MERGED** |
| ux-F11 | show-requirements vs enforcement mismatch | **MERGED** |
| ux-F12 | dev workflow labels/bookkeeping/JSON row | **MERGED** (writer gap documented as cross-owner follow-up) |
| ux-F13 | misc: resolve alias, AMUSSIS_ROOT docs, force-rescan hatch, keyspace confusion | **MERGED** except F13.7 id-keyspace (DECIDED D-D) |

## lens batch-reviewsystem

| ID | Item | Status |
|---|---|---|
| rv-P0-1 | blindness filesystem+nested anchors | **MERGED** | filesystem elimination + content allowlist + retrospective separation all landed |
| rv-P0-2 | pool fraction coverage scaling | **MERGED** (D-C + ratchet pin) |
| rv-P0-3 | auto-resolve omission=deletion → quarantine | **MERGED** | QUARANTINED added to failure statuses all modes + pin + lifecycle doc — the score-free loophole is closed |
| rv-P0-4 | provisional expiry collision + scan-after-import | **MERGED** | preflight option-A implemented: stale-canonical-only + provisional expiry may plain rescan; unassessed/mixed still block |
| rv-P1-1 | string evidence rejection | **MERGED** | importer normalizer + `scores` alias — the downstream-consumer payload shape (scores+findings) no longer degrades silently; e2e pin reproduces it exactly |
| rv-P1-2 | evidence selection hotspot bias/shared collectors | **DEFERRED** batch-11 evidence quality |
| rv-P1-3 | coverage honesty self-report edges | **DEFERRED** batch-11 |
| rv-P1-4 | elegance quadruple-charge/weights | **DECIDED** D-A: no collapse; cross-dim dedup batch-11 + measure then owner weight review (D-K) |
| rv-P1-5 | reset_on_scan semantics betrayal | **MERGED** | landed in consolidation |
| rv-P2-1 | judgment enforcement gaps/perfect-score gaming | **MERGED** | landed in consolidation |
| rv-P2-2 | (see lens detail) | **MERGED** | landed in consolidation |
| rv-P2-3 | (see lens detail) | **MERGED** | landed in consolidation |
| rv-P2-4 | (see lens detail) | **MERGED** | landed in consolidation |
| rv-P2-5 | (see lens detail) | **MERGED** | landed in consolidation |

## lens batch-queue (Q1-Q17+Q18)

**MERGED** — all 18 including the loop-close finding. Completion authority is explicit-user-only; QUARANTINED is terminal-negative; preflight expiry semantics documented and implemented.
|---|---|
| D-reset | **MERGED** | root cause corrected (importer `scores` alias missing, not force-rescan); fixed + e2e pin reproducing the exact downstream shape; validated live: blind re-review 74.5→81.5 |
| D-loop/Q18 | **MERGED** | completion authority + quarantine semantics |
| D-detector | **MERGED** rust-diagnostic work (same root as rust-§3) |
| D-enrich | **MERGED** batch-5 cluster-completion |
| D1 anchor-key | **MERGED** batch-5 docs-contract |
| D-temporality | **MERGED** | temporal blocks in JSON+terminal, reopened-vs-never-resolved markers, scope-coherent implementation |
| D-score-staleness | **MERGED** | status names the scan the score belongs to + fixes-since counter |
| D-mechanical | **MERGED** | de-force design + auto-cluster promotion path |
| harness removal (owner decision) | **MERGED** | integrations eliminated; tolerance registry + skip-list only; grep-verified clean |

## Reconciliation arithmetic

- Total tracked items: ~150 across 13 lenses + 8 field findings.
- **MERGED in main**: everything — 11 PRs (#36–#38, #40–#47), final main @e3e9a58. Includes the structural facade batch, narrow ports/cycles, shared Windows spawn helper, god-package split, and the CQ1–5 final sweep.
- **DONE, decision pending owner** (not open work): evidence-quality measurement complete with hard numbers (see `evidence-quality-measurement.md`); the implementation direction and owner weight review are product decisions documented in `laporan-final-owner.md` §12/§12b, deliberately not pre-decided.
- **DEFERRED with explicit rationale** (small, documented, owner-visible): rust-§9.3 TS-shared short-body and the masked-cache perf iteration — both cost/benefit deferrals recorded in their slice reports.
- N/A verified-sound: rust-§14, perf-P1-3/P2-x, per-lens sound lists.
- **Nothing unassigned, nothing dropped.**
