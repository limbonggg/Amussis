# Wave 3 plan — dogfood backlog fixes (verified against HEAD f5f45e9)

All items below re-verified on current main by the architect before
partitioning (the dogfood snapshot predates this session's merges, so
stale claims were expected and checked for).

## Partition A — logic/contract cleanup (files: pipeline.py, source.py,
## tools_messages.py, dispatch.py, queue_progress.py, schema.py)
1. pipeline.py _resolve_reconcile_display_phase: drop subsumed disjunct
   `bool(initial_review_ids & set(order))`; guard simplifies to
   `not fresh_boundary` (fresh already absorbs has_initial_review).
   Must stay equivalent to snapshot._derive_display_phase (docstring).
2. source.py: drop `runtime is None` branches in 5 find_* wrappers
   (find_ts_and_tsx_files, find_tsx_files, find_sql_files,
   find_js_ts_and_tsx_files, find_py_files) — find_source_files
   defaults runtime=None identically. Behavior byte-identical.
3. tools_messages.py: remove dead `backlog_clippy` param + docstring
   paragraph; update call site (nothing reads it; verified 3 hits:
   sig/doc/call).
4. dispatch.py _cmd_commit_log_record: return type -> None, drop
   `recorded` guard at caller (exceptional paths raise; single
   `return True` today). Check tests pinning the bool.
5. queue_progress.py ScoreDisplayMode docstring: rewrite LIVE/FROZEN
   bullets to match review_initial branch behavior (FROZEN when
   objective_backlog>0 else PHASE_TRANSITION).
6. schema.py ConfigView: stop handing out live mutables — deepcopy in
   _typed matching path, __getitem__, as_mapping (from_mapping already
   deep-copies in; the docstring claims read-only).

Filesize: queue_progress 525, source 772, pipeline 618,
tools_messages 667 are grandfathered — edits must not grow them;
shrink or split.

## Partition B — error observability (files:
## state_integration_denominators.py, defer_policy.py, resolve_cmd.py,
## persistence_io.py, schema.py — schema owned by A, see below)
1. _scorecard_dimensions: log WARNING on ImportError/AttributeError
   before returning None (whitelist silently disabled today).
2. defer_policy _coerce_non_negative_int/_parse_timestamp: log when
   coercing corrupt persisted values (today silent defaults).
3. resolve_cmd plan-load guard: log the exception before plan=None
   (today bare swallow of PLAN_LOAD_EXCEPTIONS).
4. persistence_io _write_state_file print+log+raise: decide ONE
   signaling convention per layer; leaf = log+raise, CLI prints.
   NOTE: drops the stderr print — check tests pinning it.

CONFLICT: schema.py is touched by A (ConfigView) and B (config
coercion warnings). ASSIGN schema.py to B; A drops item 6 and instead
takes the naming batch below (disjoint files).

## Partition C — hook bootstrap + jscpd (files: hook_registry.py,
## jscpd_adapter.py)
1. _bootstrap_language_hooks: add attempted-set guard so
   register_hooks/register run ONCE per language (success or
   failure). Failure logging is already once-only
   (_BOOTSTRAP_FAILURES_LOGGED); the entrypoint re-run is the bug.
   Reset seam for tests must exist.
2. jscpd_adapter _resolve_jscpd_command: probe local jscpd version;
   if it differs from the pinned 5.4.3 semantics, warn (or fall back
   to npx pin). Local preference today is unpinned. Keep SEC-S3
   resolution order (never scan-root-local).
   Probe must be cached per scan (one subprocess max), degrade to
   current behavior when probe fails.

## Deferred (not in Wave 3 — need design or owner decision)
- treesitter None->False in capabilities.py: DELIBERATE per its
  docstring (None = never attempted; only reachable via tree-sitter
  surface which imports the package). Reject the finding; no fix.
- verify_disappeared/upsert monoliths (merge_issues.py 1005 lines,
  verify_disappeared ~260 lines): structural refactor, separate wave
  with characterization pins first.
- persistence.py nesting, cargo parser monolith (667): same.
- Naming renames (iter_* returns list, usable_plan, etc.): mechanical
  but churn-heavy; do as their own wave with call-site sweep.
- _REPO_ROOT_CACHE staleness: verified keyed by resolved root with
  clear_repository_root_cache_for_tests hook; window narrower than
  finding claims — needs a concrete repro before fixing.
- package_organization flat dirs, scoring-signal design for 58-65
  dims: design work, not quick fixes.
