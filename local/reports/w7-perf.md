# W7 Perf — dupes prefilter, cargo prefetch, single-pass smells

Worktree `/home/viclatez/w7-perf`, branch `fix/scan-performance`. Not committed (architect integrates). No files under `languages/rust/` touched.

## P0-3 — Duplicates near-pass bucketed prefilter

**Root cause**: `_collect_near_duplicate_pairs` enumerated every pair in the 1.5× LOC band (O(n²)) and constructed a `SequenceMatcher` per surviving pair; cold cost scales with (functions ≥15 LOC sharing LOC bands)². Separately, near pairs were truncated to `_DUPES_CACHE_MAX_NEAR_PAIRS = 20_000` on store with no surfacing, so cold (all pairs reported) and warm (capped replay) scans diverged silently.

**Fix** (`amussis/engine/detectors/dupes.py`):
- `_candidate_positions` replaces the enumeration in the collector: multiset prefix filter over occurrence tokens `(line, k)` ordered by corpus frequency (rarest first). Prefix length `n − ceil(t·n/2) + 1` — derived from `ratio() = 2M/(a+b)`; verified sound for all length pairs (exhaustive 1..300 × thresholds 0–1, pigeonhole `ceil(x)+ceil(y) ≤ ceil(x+y)+1`). An earlier per-side `t·n` form was unsound for unequal lengths (advisor-reproduced) and was rejected before shipping.
- The 1.5× LOC window and `2·min/(a+b) ≥ t` length prune are applied inside candidate generation; `SequenceMatcher` runs only on prefix-overlap candidates. `_iter_near_pair_positions` remains as the reference enumeration for degenerate cases (threshold ≤ 0, empty bodies).
- Incremental mode probes postings only from changed functions.
- Truncation: cache payload records `truncated_pair_count`; `detect_duplicates(..., scan_stats=...)` reports `truncated_pairs = max(now, before)` (pairs a scan cannot faithfully report-and-replay). `phase_dupes` records reduced `dupes` coverage (`reason="near_pair_truncation"`, confidence 0.95) when > 0. Cache version bumped 1 → 2 so pre-existing v1 payloads (no truncation key, would read as clean) fail the version check and take the full-pass fallback.

**Microbenchmarks** (`/tmp/perfbench/w7/bench.py`, ws2 = gen2 corpus 4,642 extracted fns; adv5000 = 2,500 disjoint near-pairs at 20 lines):

| Shape | Cold pre | Cold post | Entries / fingerprint |
|---|---|---|---|
| adv5000 | 103.5 s | **0.17 s** (0.16%) | 2500, `e9577b71495f45cb` identical |
| adv1200 | 5.30 s | 0.05 s | 600, `20086ae91f72fe94` identical |
| ws2 | 4.39 s | 1.39 s | 57, `718faf0caa371ea0` identical |

**Pins** (`amussis/tests/detectors/test_dupes_bucketed_prefilter.py`, pre-fix fail → post pass): brute-force reference parity at thresholds 0.5/0.8/0.9 on a seeded corpus (families, fillers, repeated-line and empty bodies); uneven-length soundness (20 shared + 9 extras, ratio 0.816 ≥ 0.8); disjoint 300-fn corpus constructs **zero** `SequenceMatcher`s (pre-fix: 44,850); truncation surfacing (cap 3: stats 2, cold reports 5 clusters, warm replays 3, both surface 2); incremental change on disjoint corpus matches full scan with <20 matcher calls (pre-fix: 20,099).

One existing test updated: `test_second_language_does_not_read_first_language_baseline` asserted the old exact matcher count (3); now asserts >0 (the salt property), since the prefilter legitimately constructs fewer matchers.

## P1-1 — Cargo trio background futures

**Root cause**: clippy/check/rustdoc ran serially at their phase slots; only jscpd + lang-security were prefetched.

**Fix** (generic, zero rust imports — an L2→L3 lazy import was rejected: `arch_graph` records function-level imports and the ratchet grew):
- `prewarm_review_phase_detectors` launches ONE background task (`_run_cargo_phases_serialized`) running each selected cargo phase's own `run(path, proxy_lang)` sequentially. Proxy = copy with the LangRun `.state` object copied too (a shallow copy shares state — verified by probe: the proxy setter rewrote the real run's coverage maps; pin `test_proxy_isolates_real_langrun_state` fails pre-fix) and fresh `detector_coverage`/`coverage_warnings` installed on the copy only; per-phase exceptions are captured into the outcome and the remaining phases still run.
- `_run_phases` (`amussis/engine/scan.py`) consumes via `consume_cargo_prefetch_outcome` (facade → `shared_phases_prefetch`, keeping the `all`-scope SCC at baseline 32 ≤ budget 33): non-cargo labels return immediately (never block), cargo slots block on the trio future once, replay coverage records main-thread, and reuse `(issues, potentials)`; a captured phase error re-raises at the slot into `record_phase_failure`. No outcome → phase runs normally. Each cargo subprocess executes exactly once per scan (integration-pinned with real rust phases).

**Pins** (`amussis/tests/lang/common/test_cargo_prefetch.py`): serialized single-future launch; skip when no cargo phase selected; peak-concurrency 1; non-cargo slot never blocks on a gated future (advisor-reproduced defect); one phase raising neither aborts nor double-runs the trio and records a phase failure (advisor-reproduced defect); real rust tool phases through real `_run_phases` run each subprocess exactly once; proxy coverage replays onto the real lang; real-`LangRun` proxy state isolation (identity of real maps/lists and pre-existing entries survive proxy creation + background run; records appear only at consumption).

## P1-2 — Single-pass tree-sitter walk (conditional: TRIGGERED)

Profiling after P0-3/P1-1 at ws2 scale (1,152 files): AST smells warm (parse-cached) **1.29 s** — parse cache hits are ~0.01 s; the two detectors each walked every tree (2.18M list ops). ≥1 s trigger met, so implemented: `detect_smells_single_pass` merges `detect_empty_catches` + `detect_unreachable_code` into one walk (identical entry shapes/order/population), routed from `make_ast_smells_phase`. Warm AST smells: 1.29 s → **0.47 s**. Cohesion measured 0.014 s warm (parse-reuse already effective there; not merged). Existing tests updated to the single-pass seam (`test_treesitter_phases`, `test_phase_builders`, cxx `test_treesitter`); the two public detectors remain for other callers.

## Docs

- `reference/cli.md`: new "External tool timeouts" section — jscpd 120 s default, `AMUSSIS_JSCPD_TIMEOUT_SECONDS` override, reduced-coverage semantics. `jscpd_adapter.py` itself unchanged (docs note only, per ownership).
- CHANGELOG `[Unreleased]` → `### Fixed`: dupes prefilter + visible truncation; cargo background trio.

## Files touched

- `amussis/engine/detectors/dupes.py` — prefilter, truncation surfacing, `scan_stats`
- `amussis/languages/_framework/base/shared_phases_prefetch.py` — cargo task/consumer, outcome stash
- `amussis/languages/_framework/base/shared_phases_review.py` — dupes truncation coverage
- `amussis/engine/scan.py` — slot consumption in `_run_phases`
- `amussis/languages/framework.py` — `consume_cargo_prefetch_outcome` facade export
- `amussis/languages/_framework/treesitter/analysis/smells.py`, `.../treesitter/phases.py` — single-pass walk
- Tests: new `test_dupes_bucketed_prefilter.py`, `test_cargo_prefetch.py`; updated `test_treesitter_phases.py`, `test_phase_builders.py`, `test_shared_phases_detector_cache_lang_salt.py`, `cxx/tests/test_treesitter.py`
- `CHANGELOG.md`, `reference/cli.md`

## Gates

- `make lint typecheck arch ci-contracts`: **green** (typecheck fixed one `int(object)` narrowing; arch SCC back to baseline 32/33 after moving the consumer into the prefetch module — no budget bump).
- Scoped tests (all touched areas incl. rust plugin tests, arch boundaries): **567 passed** after the cache-version + proxy-state fixes.
- Broad sweep `.venv/bin/python -m pytest -q amussis/tests/`: **11,448 passed, 20 skipped, 1 failed** — the sole failure is the documented pre-existing `test_scorecard.py::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card` (PIL/font on this host; verified failing on stashed baseline). First sweep run also exposed the salt-test matcher-count pin (updated above; re-verified green).

## Deferred / rejected

- **Deferred**: single-pass walk for cohesion — measured 0.014 s warm at ws2 scale; parse reuse already bounds it. Revisit if a profiling pass at larger scale shows otherwise.
- **Rejected (with evidence)**: per-side `t·n` prefix bound (unsound for unequal lengths; replaced by verified `t·n/2` form); L2→rust lazy import for cargo runners (arch upward edge + cycle; replaced by generic phase-run task); budget bump 33→34 (avoided by consumer relocation).
- **Out of ownership (not touched)**: P0-1/P0-2 rust text-cache work belongs to RustDetectorWorker. Note ws2 phase timings still show Rust API+policy ~5.8 s and coupling ~2.2 s — those are P0-1/P0-2 territory.

## Residual risk

- Prefilter soundness rests on the multiset-occurrence-token argument; the parity pin covers seeded shapes incl. repeated lines, unequal lengths, and multiple thresholds. A future change to `ratio()` semantics or the length prune must re-verify `_prefix_length`.
- Cargo proxy copies the LangRun `.state` object shallowly: a cargo phase mutating shared *nested* state (e.g. entries inside `review_cache` dicts) would still leak across the copy. Current rust tool phases only read config and write coverage (fresh channels on the proxy); the exactly-once + coverage-replay + state-isolation pins cover the present contract. Threading note: consumption replays coverage main-thread; background writes hit only the proxy's copied state.
- Honesty note: ws2 cold dupes improved 4.39 s → 1.39 s (~32%, single samples; the ≤25% criterion was the adversarial-density shape, met at 0.16%). The pre-existing scorecard PIL failure is baseline-identical (verified on stashed baseline).
