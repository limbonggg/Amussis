# W1 completion — behavioral hotspot weighting

## Outcome

Done. Implemented per the packet spec, committed locally on
`feat/1-autonomous` as `8ac7f7a` ("feat(queue): behavioral hotspot
weighting from git churn"). Not pushed; no PR. Worktree
`/home/viclatez/w-w1`.

## What changed

| File | Change |
|---|---|
| `amussis/base/git_churn.py` (new, 87 lines) | `collect_file_churn(repo_root, *, since_days=90, timeout_s=5.0) -> dict[str, int]`. One bounded `git -C <root> log --since=<N> days ago --name-only --pretty=format:`; backslashes normalized to `/`; `{}` on any failure (no git, timeout, rc≠0, empty, bad HEAD); in-process cache keyed by `(root, HEAD, since_days)`; never raises. Reuses `exec_resolution.resolve_tool_path`/`prepare_spawn_command` like `git_context.py`. |
| `amussis/engine/_work_queue/behavioral.py` (new, 63 lines) | `behavioral_multiplier(file_path, churn, issue_counts) -> float` in `[1.0, 1.5]`: `1.0 + 0.5 * churn_percentile * min(1, issues/5)`. Pure, deterministic. |
| `amussis/engine/_work_queue/ranking.py` (+71) | `enrich_with_impact` gains keyword-only `project_root=None`; computes churn once via `get_project_root(project_root=...)`, per-file multipliers once per distinct file (O(distinct files × churn values), guarded by `if churn`), multiplies `estimated_impact` for file-scoped items, stamps `behavioral_hotspot = round(m, 3)` only when `m > 1.0`. |
| `amussis/engine/_work_queue/types.py` (+1) | `behavioral_hotspot: float` added to `QueueItemCommon` (mostly-total=False contract, so optional at runtime). |
| `amussis/tests/base/test_git_churn.py` (new) | 6 tests. |
| `amussis/tests/engine/test_behavioral_hotspot.py` (new) | 10 tests (6 multiplier units + 4 ranking effects). |

No schema changes, no score changes — `estimated_impact` (queue order only)
is the sole consumer. `next` display untouched; the stamp is future-display
metadata.

## Design decisions (within the packet's fixed design)

1. **File resolution**: `detail["file"]` first, then top-level
   `item["file"]` (`QueueItemCommon.file`; issues carry the top-level field
   per `WorkItemQueueItem`/`make_issue`). Windows spellings normalized
   before lookup.
2. **Issue density**: counted from the items being ranked (clusters expand
   `members` once each) — no extra state read, and identical to state-issue
   counts for issue items since the queue is built from them.
3. **Percentile ties**: files at the same churn share one rank;
   `(below_or_equal - 1) / (n - 1)` remaps so the coldest file is 0, the
   hottest is 1, and a **single-file distribution is neutral (0)** —
   relative hotness needs a comparison set, and a lone tracked file is the
   common small-repo case. Ties test pins the shared-rank value.
4. **Cache keyed by HEAD**: `(str(root), head_sha, since_days)`; a new
   commit invalidates. Cached dicts are copied on return so callers can't
   corrupt the cache. `since_days` is in the key so window variants don't
   collide.
5. **`project_root` parameter**: keyword-only on `enrich_with_impact`,
   defaulting to the existing `get_project_root()` helper (env/runtime/CWD).
   Keeps the production call site (`finalize.py`) unchanged and lets tests
   point at a temp git repo without chdir.

## Deviations from the packet (with reasons)

- **Timeout failure is not cached.** The packet says cache keyed by
  `(root, HEAD)`; a timed-out `log` run returns `{}` **without** storing it.
  Caching a transient timeout would pin `{}` until HEAD moves — a slow clone
  would lose hotspot weighting for the whole session. Slow-but-successful
  results (including small ones) are cached; only already-empty results are
  re-attempted. The `test_collect_file_churn_times_out_to_empty` pin covers
  the observable contract (`{}`), not the cache policy.
- **`since_days` included in the cache key** (superset of the packet key):
  correctness for callers using different windows in one process.
- **Two test-expectation fixes during development** (no production-code
  change): (a) `git log --since="0 days ago"` / negative windows match
  today's commits, so the window test uses a 200-day-old commit against
  90/365-day windows; (b) equal-impact tiebreak ordering is by item id, so
  the no-churn test pins that exact pre-existing order instead of input
  order. Also fixed one real bug found by the tests: `behavioral_multiplier`
  now normalizes **issue-count keys** too, not just the queried path.

## Tests (exact names)

Fail-pre: both new test modules failed at collection
(`ModuleNotFoundError`) before implementation. Post: all pass.

`amussis/tests/base/test_git_churn.py`:
- `test_collect_file_churn_counts_touches_per_file` — temp repo, 3 commits
  touching different files → `{"src/a.py": 3, "src/b.py": 2, "src/c.py": 1}`
- `test_collect_file_churn_degrades_on_non_git_dir` → `{}`
- `test_collect_file_churn_degrades_on_missing_dir` → `{}`
- `test_collect_file_churn_respects_since_window` — 200-day-old commit:
  excluded at 90, included at 365
- `test_collect_file_churn_times_out_to_empty` — `timeout_s=0.001` → `{}`
- `test_collect_file_churn_cached_until_head_moves` — cached value, then
  refresh after new commits move HEAD

`amussis/tests/engine/test_behavioral_hotspot.py`:
- `test_multiplier_bounds_and_density_saturation` — hot saturated = 1.5,
  cold = 1.0, zero issues = 1.0, oversaturation clamped
- `test_multiplier_empty_churn_is_neutral`
- `test_multiplier_percentile_ties_share_rank` — tied middle files equal
- `test_multiplier_single_file_distribution_is_neutral`
- `test_multiplier_deterministic_and_normalizes_paths`
- `test_multiplier_partial_density_scales_linearly`
- `test_enrich_hot_file_outranks_equal_cold_item` — equal dimension impact,
  hot file first via `item_sort_key`, stamp present/absent correctly
- `test_enrich_detail_file_fallback_and_density_from_items` — `detail.file`
  resolution; five items saturate density
- `test_enrich_without_churn_preserves_order` — non-git root: equal impacts,
  no stamp, order = pre-existing id tiebreak
- `test_enrich_without_dimension_scores_stamps_nothing`

## Gates (run in the worktree, `.venv/bin/python`)

| Gate | Result |
|---|---|
| `make lint` | pass |
| `make typecheck` | pass (624 files, incl. new modules — both packages are on the mypy allowlist) |
| `make arch` (import-linter) | pass, 3 contracts kept |
| Arch boundary ratchets (`test_arch_boundaries.py`, filesize, facade, typecheck, lifecycle) | 55 passed — base(L0)→engine(L4) edge legal; new modules 87/63 lines ≤500; ranking.py 376 lines |
| New tests | 16 passed |
| Queue/plan suites (`tests/review/test_work_queue*`, `test_queue_snapshot`, `tests/engine/test_queue*`, `tests/plan`, `tests/commands`) | 194 + 4553 passed |
| Scan/review/engine suites | 1496 passed |
| Broad sweep (`pytest -q`, whole configured testpaths) | **13,553 passed, 20 skipped, 1 failed** |

The single broad-sweep failure is
`test_scorecard.py::TestScorecardRendering::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
— the PIL/font wrapping assertion. Verified pre-existing: it fails
identically with this change stashed (`git stash --include-untracked` →
same failure → restored). Exempt per packet (scorecard PIL/font
environmental failure); untouched by this change.

## Residual risk / notes

- **Per-invocation subprocess cost**: `enrich_with_impact` now runs up to two
  bounded `git` calls (HEAD + log) per queue build when dimension scores
  exist. HEAD-keyed caching makes repeat builds in one process free after
  the first; a cold CLI invocation pays ≤10s worst case (5s×2), typically
  milliseconds. Both degrade to `{}` on timeout — queue order falls back to
  pre-change behavior.
- **Untracked/renamed files**: churn counts historical paths; a renamed file
  keeps its old path's churn under the old spelling and starts at 0 under
  the new one. Acceptable for a 90-day window; revisit if rename-blindness
  ever shows up in measurement.
- **Stamp visibility**: `behavioral_hotspot` rides on queue items (incl.
  serialized `next` payloads) only when >1.0; no display change shipped, per
  packet ("keep the multiplier internal ... for future display").
