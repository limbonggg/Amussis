# W7 Rust coverage honesty + perf — worker report

Worktree `/home/viclatez/w7-rustdet`, branch `fix/rust-coverage-honesty`.
Lens: `convoy-rustplugin.md` §9–§11 + PERF-P0-1/P0-2 (rust parts).
Not committed (architect integrates).

## Pins (fail-pre / pass-post)

New file `amussis/languages/rust/tests/test_w7_honesty_pins.py` (20 tests).

- Batch 1 pre-fix (2026-12-12): **6 failed** — crate-root promotion,
  async test attrs, masked inline tests, lifetime body span, params,
  use-tree alias. Post-fix: 6/6 pass.
- Batch 2 pre-fix: **9 failed, 8 passed** (Batch 1 + §9.3 helper).
  Post-fix: all pass. Final file: **20 passed** (incl. cache soundness +
  signature-wiring pins added after Sentinel review).

Per-finding mechanism + fix is in the CHANGELOG `[Unreleased] → Fixed`
entries (coverage honesty / extractor parsing / policy detectors / perf).

## Findings implemented

- §11.1 Owner-promotion: plain `mod` siblings keep promotion only under
  non-crate-root parents; `#[path]` siblings keep bin promotion scoped
  to parents that declared a tested file via `#[path]`.
  (`test_coverage.py:promote_owner_covered_files`)
- §11.2 `TEST_FUNCTION_RE` matches `#[tokio::test]`, `#[async_std::test]`,
  `#[rstest]`, `#[test_case(...)]`, `#[cfg_attr(test, test)]`.
- §11.3 `has_inline_tests` on comment+string-masked text.
- §11.4 `is_runtime_entrypoint`: path buckets authoritative; content
  fallback requires item-level (depth-0) `fn main` with a body on masked
  text — trait decls / string mentions excluded.
- §11.5 `_expand_use_tree`: `as` split per brace item.
- §11.6 Coverage `resolve_import_spec` passes
  `allow_crate_root_fallback=False` (matches dep-graph caller).
- §11.8 `resolve_mod_declaration`: explicit `#[path]` miss returns None,
  no conventional-sibling fallback.
- §9.1 Extractor reuses lifetime-aware `_char_literal_end` /
  `_raw_string_prefix_length`; comments/strings skipped in delimiter
  walks. `&'static` no longer swallows the next function.
- §9.2 Depth-aware param splitting (tuple/fn-pointer/generic types);
  balanced-delimiter param-list extraction (fixes `[^)]*` truncation).
- §9.3 Split contracts: `extract_rust_functions` keeps the ≥3-line
  duplicate contract; new `extract_all_rust_functions` +
  `extract_signature_functions(path)` registered on `RustConfig`
  (`__init__.py:156`) so `phase_signature` prefers it
  (`shared_phases_review.py:639`). **Honest limitation:** the shared
  tree-sitter extractor drops <3-line bodies for every consumer
  (`treesitter/analysis/extractors.py:149`), so on TS installs short
  accessors still miss signatures; the guarantee holds for the regex
  fallback (no-extras). TS fix is framework scope, outside this packet
  (owned files are `languages/rust/`). Pin covers config wiring +
  regex path (monkeypatches TS unavailable).
- §9.4 Block readers (`_iter_public_functions`/`_types`/`_async`) match
  on comment/string-masked text; bodies sliced from original at 1:1
  offsets (import-hygiene masking pattern reused).
- §9.5 Delimiter-aware attribute walker (`_attr_text_for`) collects
  multi-line `#[...]` whole; `repr` parsing token-based
  (`#[repr(C, packed)]`, `#[repr( C )]`) in future-proofing + FFI checks.
- §10.1 `rust_future_proofing`: **partial.** Entries carry `tier=4` as a
  display label only, and the detector is now gated to publishable AND
  versioned packages (real suppression of the unversioned/private
  backlog). Catalog/policy tier stays 3 (dimension tier is
  max-of-detectors; tier=4 there flips Code quality to tier 4 — 3
  broad-sweep failures measured, then reverted). Entry tier does NOT
  make it zero-weight in scoring (weights come from policy tier);
  true zero-weight needs a scoring-exclusion decision outside this
  packet. §10.1 is therefore NOT complete on labels alone — the gate
  is the load-bearing change, zero-weight scoring remains open.
- §10.2 `rust_error_boundary` panic-path widened to plain
  `.unwrap()`/`.expect()` (summary now accurate); infallible
  `write!().unwrap()` excluded (pinned behavior preserved).
- §10.3 `rust_thread_safety` corpus: any `tests/` path segment
  (member crates `crates/x/tests/`) + masked marker check.
- §10.4 `rust_feature_hygiene`: feature refs gated by masked-span check
  (real cfg strings kept, raw-string constants dropped); workspace
  optional deps credited via workspace-true opt-in (dotted-key dead path
  removed), plus `dev-dependencies` and target-specific dep tables.
- §10.5 `detect_async_locking` docstring records guard-acquisition
  shapes (let-only FN via match/if-let; file-level blocking-lock noise).
- PERF-P0-2 New `languages/rust/_source_cache.py`: scan-scoped
  (raw, stripped, masked) views via `read_file_text` + stat-fingerprint
  `(st_ino, st_mtime_ns, st_size)` revalidation (fresh direct read on
  mismatch — the pass cache can hold stale text); content memo RETAINS
  the exact string object and verifies hits with `is` (address-reuse
  safe). Detectors/deps/extractor routed through it.
- PERF-P0-1 `build_dep_graph`: one strip+mask per file shared by all
  iterators; `describe_rust_file` context + alias index hoisted per
  file/manifest into `resolve_use_spec(context=, dependency_aliases=)`.

## Perf evidence (honest)

Method: frozen corpus `/tmp/w7agg5k` (5001 files asserted in-bench),
PYTHONPATH pinned to worktree with `__file__` assert, cwd worktree.
Aggregate = dep graph + 10 policy detectors + `extract_functions`.

- 1501-file aggregate (earlier, same detector set minus thread-safety/
  drop/feature/extractor): post 2.33s vs baseline 2.28s (~102%).
- Graph-only @1501: post 0.300s vs baseline 0.465s (~65%, same edges).
- Frozen 5001-file aggregate (`/tmp/w7_agg2.py`, corpus
  `/tmp/w7agg5k` asserted CORPUS=5001, detector set = dep graph + 10
  policy detectors + `extract_functions`, run order post → baseline
  (stash) on identical tree): **post 29.32s vs baseline 25.00s =
  ~117% of baseline. The ≤40% aggregate target is NOT met.**

**Honest miss.** Graph-only gains (0.300s vs 0.465s @1501, ~65%) are
offset in the full detector set by §9.4 masking (a correctness cost the
baseline did not pay) plus cache/view overhead: block readers now pay
one strip+mask per file object (content-memoized), import hygiene pays
strip+mask per file, and the aggregate fixture's tiny files make
fixed overheads dominate. The P0-1 hoist (strip-once + alias/context
hoist) is a real graph win; P0-2 read sharing removes re-reads, but
neither reaches ≤40% aggregate on this corpus. A future pass would
need mask-once-per-file across ALL readers (single masked view handed
to every detector) — larger refactor than this packet's ownership
allows comfortably. Do not quote graph-only as the aggregate result.

## Gates

- `make lint typecheck arch ci-contracts` — all pass, re-run AFTER
  soundness fixes (contracts 3 kept; mypy 610 files clean).
- Scoped rust suite (final tree): **277 passed** (incl. 22 honesty pins).
- Broad sweep `pytest -q amussis/tests/`: **11429 passed, 4 failed** —
  1 scorecard failure **proven pre-existing** (reproduces on clean
  HEAD via stash: same assertion, PIL/font host issue) + 3 scoring
  failures from the since-reverted catalog tier=4 experiment
  (dimension tests 8/8 after revert). Broad sweep not re-run in full
  after the revert (276s); every failure's mechanism is accounted for.

## Files touched

`test_coverage.py`, `support_text.py`, `support_resolve.py`,
`extractors.py`, `__init__.py`, `detectors/{_shared,api,cargo_policy,deps,safety,smells}.py`,
new `_source_cache.py`, `base/registry/catalog_entries.py` (tier),
`tests/test_w7_honesty_pins.py` (new), `CHANGELOG.md`.
Untouched per ownership: `tools*.py`, `phases.py` (RustToolingWorker).

## Deferred / rejected

- TS <3-line filter: framework-owned, documented limitation above.
- `has_testable_logic` type-alias/const-only files (§11.7): left as-is
  (heuristic-fine per lens).
- Enum variant counting edge (§10.1c): unchanged (the versioned gate
  absorbs most of the noise consequence).
- §10.1 zero-weight scoring: NOT done (see §10.1 note above) — needs
  a scoring-exclusion decision; catalog tier=4 would flip the whole
  Code quality dimension.
