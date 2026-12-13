# Amussis Performance Profile — convoy review

Repo: `/home/viclatez/Project/Amussis` (read-only; all measurements on
synthetic workspaces in `/tmp/perfbench/`, never the repo).

**Scale correction (important):** an earlier draft measured a 576k-LOC
proxy and mislabeled it bractea-scale. All magnitudes below are from a
**realistic 79k-LOC / 4.9 MB / 1,152-file / 4,642-function** workspace
(`ws2`, gen2.py: varied file sizes, `use` once per file, varied function
sizes) — approximately bractea's 68k LOC. The first proxy (576k LOC,
24k use-specs, 24k same-size functions) is cited only where its
mechanisms were profiled; its seconds are **not** bractea seconds.

## Where the 44 s cold scan goes

Rust `full` profile = 15 sequential phases (`rust/__init__.py:93-140`,
`engine/scan.py:140-160`). Measured at ~68k-LOC scale (ws2, cold caches,
proper `LangRun` via `make_lang_run`):

| Phase | ws2 (79k LOC) | Mechanism |
|---|---|---|
| Rust API + cargo policy (10 detectors) | **3.10 s** | P0-2: each re-reads+re-strips corpus; import_hygiene 0.97 s, unsafe 0.56 s, drop 0.36 s, async_locking 0.32 s |
| Duplicates (cold) | **3.84 s** (warm 0.01 s) | P0-3: O(n²) near-pair pass; cache makes rescan ~free |
| Coupling + orphaned | **1.51 s** | P0-1: `build_dep_graph` — 3 strips + 1 mask per file |
| Boilerplate (jscpd subprocess) | 1.45 s | external npx; prefetched in background thread |
| AST smells (tree-sitter ×2 walks) | 1.04 s | parse cache reused; walks dominate |
| Code smells (regex) | 0.77 s | P0-2 re-read/re-strip |
| Security (cold) | 0.91 s (warm ~0.1 s) | full-corpus regex once cold; detector cache works |
| Structural (large+complexity+flat) | 0.54 s | `count_lines` + `read_text` + 5 regexes/file |
| Signature | 0.50 s | shared extraction cache |
| Test coverage | 0.35 s | reuses dep graph built by coupling phase |
| Responsibility cohesion | 0.007 s* | *0 issues found in synthetic; cost is tree-walk-bound — on the 576k proxy it was 10.4 s (×~0.12 LOC ⇒ ~1.2 s at 68k) |
| Subjective review | 0.003 s | trivial |

**Total Python phases: ~14 s** at 68k-LOC scale. Cargo trio on a synthetic
8-crate/2,880-fn workspace: cold check 0.45 s, clippy 0.59 s, doc ~0.3 s;
warm rescan serial trio ~0.9 s. On the real bractea workspace (68k LOC,
real deps, proc-macros), cold cargo compile is plausibly **the largest
single block of the 44 s** [INFERENCE — real-workspace cold compile not
measured; no tracked-file writes allowed]. The remaining ~25–30 s is
consistent with: cargo trio cold + stale-target rebuilds + the ~14 s
Python phases above (at bractea's real file/function distribution).

---

## P0 — major

### P0-1. `build_dep_graph`: 3 strips + 1 mask per file, plus per-spec index rebuild — 1.5 s at 68k (still 3rd-largest Python phase)

- **Where**: `rust/detectors/deps.py:23-70`; `support_resolve.py:70`
  `resolve_use_spec`; `support_modules.py:150`
  `build_local_dependency_alias_index`.
- **Mechanism** (cProfile at ws2 scale, 24.4M calls / 5.9 s profiled):
  - `strip_rust_comments`: **3,456 calls** (3 per file × 1,152), 2.9 s
    cumtime — `iter_use_specs`, `iter_mod_targets`, `iter_include_files`
    each strip the same content; `_iter_use_specs_with_pattern` adds
    `mask_rust_string_literals_preserve_lines` (1.0 s).
  - `resolve_use_spec`: 1,121 calls, 1.6 s cumtime. Each call invokes
    `build_local_dependency_alias_index` (`support_modules.py:150-162`),
    which does `manifest_dir.resolve()` + `find_workspace_root()` +
    `sorted((name, str(path.resolve())) for …)` over the full package
    index **before** reaching the `lru_cache`d inner — the cache only
    saves the alias extraction, not the key construction. 40,755
    `Path.resolve()` calls per graph build at ws2 scale (798k on the
    576k proxy). At bractea scale: ~1,100 use-specs × ~30 packages
    ≈ 33k resolves — seconds-minutes on the proxy, ~0.7 s here.
- **Fix direction**: (a) hoist alias index + `describe_rust_file` per file
  (compute once, pass into `resolve_use_spec`); memoize the sorted-items
  tuple keyed by package-index identity. (b) Strip+mask once per file,
  pass to all three iterators. Expected: graph 1.5 s → ~0.4 s.

### P0-2. Rust detectors bypass the scan-scoped text cache — every detector re-reads and re-strips the corpus (~5 s aggregate at 68k)

- **Where**: scan enables `file_text_cache` (`base/discovery/source.py:168`,
  `enable_file_cache`), and Go/Kotlin/Python/TS detectors read through
  `read_file_text` (cache-backed). **Rust detectors use
  `read_text_or_none`** (`support_manifest.py:28`: direct
  `Path(resolve_path(...)).read_text()`) — **zero** `read_file_text` hits
  in `languages/rust/`. Each of ~10 policy/safety/smells/deps phases
  re-reads every `.rs` file and re-runs its own strips:
  `detectors/api.py:35,67,118,160`, `cargo_policy.py:37`,
  `safety.py:28,94,138`, `smells.py:48-61`, `deps.py:37`.
- **Magnitude** (ws2): policy 3.10 s + smells 0.77 s + graph's strip share
  ≈ **4–5 s of redundant read+strip** at 68k LOC (25 s on the 576k proxy).
  Content reads themselves are cheap (~0.15 s/corpus); the repeated
  pure-Python `strip_rust_comments` char-scan (`support_text.py:32-93`,
  ~1.0 s/corpus-pass) dominates.
- **Fix direction**: route Rust detectors through a scan-scoped content
  cache storing `(raw, stripped_preserve_lines)` — either reuse
  `file_text_cache` via `read_file_text` plus a stripped-text companion,
  or a Rust-local cache keyed by resolved path (same lifetime discipline
  as `ParseTreeCache`). Composes with P0-1.

### P0-3. Duplicates near-pass is O(n²) cold; warm cache makes it free — but results differ cold vs warm

- **Where**: `engine/detectors/dupes.py:323` `_collect_near_duplicate_pairs`;
  `_iter_near_pair_positions` (`dupes.py:283`) yields all pairs in a 1.5×
  LOC window.
- **Measured**: ws2 (4,642 fns, varied sizes): cold **3.84 s**, warm
  (in-process cache) **0.01 s**. 576k-LOC templated proxy (24,000
  same-size ≥15-LOC fns — worst-case density, not bractea): killed at
  600 s; 3,000-fn slice cold 35 s. **Do not extrapolate the proxy number
  to bractea**: bractea's real 44 s scan completed dupes within budget,
  so its candidate density × LOC-variance pruning is far more favorable.
  Cold risk scales with (functions ≥15 LOC sharing LOC bands)² — a
  large generated-code-heavy workspace is the trigger scenario.
- **Correctness-adjacent**: near pairs truncated to
  `_DUPES_CACHE_MAX_NEAR_PAIRS = 20_000` (`dupes.py:22,242`) on store;
  warm scans only replay stored pairs + changed-function pairs, so pairs
  beyond the cap stay missing while functions are unchanged — **cold and
  warm scans can report different dupes clusters**. [INFERENCE from
  `_load_cached_near_pairs` + incremental-only design.]
- **Fix direction**: bucket by (loc-band, token-shingle) and only
  `SequenceMatcher` within buckets; surface truncation in coverage
  records. At minimum document cold/warm variance.

---

## P1 — moderate

### P1-1. Cargo trio serial; only jscpd + lang-security are prefetched

- **Where**: `engine/scan.py:140-160` sequential phases; prefetch pool
  (`shared_phases_prefetch.py:40`, 2 threads) covers boilerplate and
  lang-security only.
- **Measured** (ws2-adjacent synthetic, 8 crates): cold check 0.45 s /
  clippy 0.59 s / doc 0.3 s; warm serial trio 0.91 s. On bractea, cold
  cargo is likely 15–30 s of the 44 s [INFERENCE]. Cargo's target-dir lock
  serializes concurrent builds anyway, so parallelism gain is bounded on
  cold builds; on warm rescans, launching clippy/check/doc as background
  futures at scan start (consume at phase slots, like jscpd) hides most
  of the trio behind Python phases.
- **Fix direction**: extend prefetch to a cargo subprocess future; keep
  phase-order consumption. Also: jscpd timeout default is **120 s**
  (`jscpd_adapter.py:54`, env-overridable) — reasonable; state it in docs.

### P1-2. Tree-sitter phases re-walk trees per phase (parse reuse works)

- `ParseTreeCache` (`treesitter/imports/cache.py:173`): shared across
  phases within a scan, 32 MB budget, LRU eviction. AST-smells runs two
  detector walks (3.9 s cold → 1.5 s warm on 576k proxy; 1.04 s at ws2);
  cohesion re-walks again. Costs are linear Python tree walks.
- **Fix direction**: single-pass multi-detector walk per file, or accept
  (bounded, linear). Low priority vs P0s.

### P1-3. State save/merge path — all negligible at bractea scale (measured, closed)

- `mutate_state` (`persistence.py:781`): lock→load→serialize→compare→
  write; no-op mutations skip the write. `save_state` (`persistence.py:641`)
  always writes (used post-merge with `stats_fresh=True` to skip double
  recompute — correct).
- Measured at 1,652 items / 0.86 MB: load 11 ms, `recompute_stats` 14 ms,
  serialize 4 ms, `save_state` (backup rotation + file fsync + dir fsync)
  33 ms, `mutate_state` cycle 29 ms no-op / 53 ms with-change,
  `merge_scan` (1,450 fresh issues, incl. attribution) 130 ms.
- Lock (`base/file_lock.py:184`): flock, 0.1 s polls, 30 s default timeout
  (measured: raises at exactly timeout). A stuck holder stalls commands
  for the full timeout — acceptable, visible.
- **Queue costs**: `build_queue_snapshot` ~11 ms at 1,652 items;
  `queue_context` shares one snapshot per invocation (0.2 ms reuse);
  `next --explain --scope` builds a second scoped snapshot
  (`queue_flow.py:529`, +11 ms); `_build_item_partitions` calls
  `build_triage_snapshot` twice internally (1.3 ms each). Per-command
  total ~11–33 ms. **Not a scan-cost factor.**
- **Verdict**: no action. At 10× state size these stay <0.5 s.

---

## P2 — minor / correctness-adjacent

### P2-1. Detector cache (`cache-rust.json`): invalidation sound, envelope is output-only (by design — verified)

- Per-detector payloads are keyed by **input fingerprints**
  (`_file_fingerprint`: content bytes + salt incl. memoized
  `compute_tool_hash()` + external-tool identity,
  `shared_phases_cache.py:199`) — verified: 1-file edit flips fingerprint;
  security warm cross-process 0.12 s vs 5.5 s cold (576k proxy).
- The file-level envelope fingerprint (`save_detector_cache`,
  `persistence.py:710`: blake2b of sorted compact JSON of the whole
  payload) is an **output hash only** — it decides "don't rewrite an
  unchanged cache file", never "skip a scan". That is correct layering,
  but note `save_detector_cache` always serializes the full payload
  before comparing (cost paid even when skipping the write).
- Degraded security results are not stored (recomputed next scan) —
  correct. No byte-size clamp on the artifact; growth bounded only by
  dupes' 20k-pair cap. At bractea scale the payload is a few MB; revisit
  if dupes candidates/outputs grow 10×.

### P2-2. Regex compilation: non-issue (verified)

`scan_pattern_smells` passes pattern strings to `re.finditer` per file,
but CPython's module pattern cache makes this a dict hit for the ~10
catalog patterns (600 iterations = 0.16 s, scan-bound). `inspect.signature`
per file×signal in complexity: 6 ms/600 files. `line_preview` re-splits
per match — matters only for pathological match-dense files.

### P2-3. `compute_tool_hash` — 50 ms cold, memoized per CLI invocation

Reads every package `.py` (`base/tooling.py:22`, skips tests); memoized
via `tool_hash_memo_scope` in `cli.py`. Direct-API callers without the
scope pay 50 ms per fingerprint computation. Negligible.

### P2-4. Rustdoc phase budget — evidential correction

The 600 s default (`tools.py:360`, `max(tool_timeout, 600)`) exists to
bound the per-package loop. **Correction to an earlier draft**: the 805 s
E2E incident cited in that docstring was *clippy* burning a user-raised
600 s timeout under load (local warm re-run: 0.23 s) — it evidences the
value of *a* phase budget for rustdoc, not that rustdoc itself burned
805 s. Keeping 600 s is defensible given the stated rationale (cold scan
was 62 s at the time); revisit only if a rustdoc-specific slow incident
appears. Per-package fallback is deadline-bounded correctly.

---

## Answers to the assignment's specific questions

- **Queue rebuilt on every command?** Per invocation from memory, ~11 ms;
  shared-context reuse within a command. Not a cost at any current scale.
- **fsync / rotation / lock?** ~33 ms per save incl. backup rotation
  (full JSON re-parse to validate primary before promoting to `.bak` —
  correct fail-closed behavior). Lock polls 0.1 s, 30 s timeout.
- **Merge/scoring redundancy?** `merge_scan` recomputes over full
  inventory once (14 ms) + attribution; `stats_fresh` avoids the second
  recompute on save. 130 ms total. Non-issue.
- **Tree-sitter reuse?** Yes, scan-scoped `ParseTreeCache`. Regex-based
  Rust detectors don't use it (P0-2).
- **`cache-rust.json` clamping?** None; bounded by dupes 20k-pair cap only.
  Invalidation correct (content-hash fingerprints per detector).

## Top 5 (prioritized)

1. **P0-2 — Route Rust detectors through the scan text cache (+ stripped
   companion).** ~4–5 s at 68k today; the cache infrastructure already
   exists and other languages use it. Highest leverage-per-line.
2. **P0-1 — Hoist alias-index/context out of per-spec resolution; strip
   once per file in dep-graph builder.** 1.5 s → ~0.4 s at 68k; removes
   3× strip redundancy that also inflates P0-2's aggregate.
3. **P0-3 — Bucketed near-duplicate prefilter + visible truncation.**
   Cold-scan tail risk on function-dense workspaces; cold/warm result
   variance is a correctness smell, not just perf.
4. **P1-1 — Background-launch cargo trio at scan start (prefetch futures).**
   Hides warm-trio latency (~1 s) behind Python phases; insurance if
   bractea cold compile dominates further as deps grow.
5. **P1-2 — Single-pass tree-sitter walk for smells+cohesion.** ~1–2 s at
   68k; only if a profiling pass after #1–2 shows it mattering.

## Method notes

- ws2: 1,152 files / 79k LOC / 4.9 MB / 4,642 fns, varied sizes (gen2.py).
  Phases driven via `make_lang_run` + `_build_zone_map` +
  `_select_phases`, mirroring `run_scan_generation` cache enablement.
- The 576k-LOC proxy (first draft) is retained only for mechanism
  profiles (cProfile call counts); its absolute seconds must not be read
  as bractea magnitudes. Scripts: `/tmp/perfbench/bench17.py`,
  `bench18.py`, `gen2.py`.
- Not measured: cold cargo compile on the real bractea workspace (would
  need writes outside /tmp); bractea dupes candidate count. Both flagged
  [INFERENCE] where used.
