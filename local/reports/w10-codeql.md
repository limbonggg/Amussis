# CodeQL high-severity triage (8 alerts, repos/limbonggg/Amussis) — revised after review

Worktree: `/home/viclatez/w10-codeql`, branch `fix/codeql-alert-triage` (off `c7b3e8d`). No commits. Threat model: local CLI also run in CI on public repos (CI logs public); debug requires explicit `--log-level debug` opt-in (default `WARNING`); tool scans untrusted repositories, so repo-controlled `.amussis/state.json`/`plan.json` contents and exception text from load paths are attacker-influenced and must not be reproduced in WARNING/ERROR logs or stderr notices.

Alert inventory (all `state=open`, ref `refs/heads/main`, 2026-12-12, `security_severity=high`):

| # | Rule | Sink (main) | Verdict |
|---|------|-------------|---------|
| 1 | py/clear-text-logging-sensitive-data | `amussis/base/output/fallbacks.py:29` `stderr_best_effort` print | FIXED at callers (blocking) — no dismissal needed |
| 2 | py/clear-text-logging-sensitive-data | `amussis/base/log_fallbacks.py:27` `log_best_effort_failure` debug | FIXED (blocking) — no dismissal needed |
| 3 | py/clear-text-logging-sensitive-data | `amussis/base/log_fallbacks.py:36` `log_best_effort` logger.log | FIXED at callers (blocking) — no dismissal needed |
| 4 | py/clear-text-logging-sensitive-data | `amussis/app/commands/plugins.py:68` pin digest display | FALSE POSITIVE — dismissal below |
| 5 | py/clear-text-logging-sensitive-data | `amussis/app/commands/plugins.py:71` pin digest display | FALSE POSITIVE — dismissal below |
| 6 | py/clear-text-logging-sensitive-data | `amussis/base/config/trust.py:145` warning | FALSE POSITIVE — dismissal below |
| 7 | py/incomplete-url-substring-sanitization | `amussis/languages/rust/tests/test_support.py:42` | FALSE POSITIVE (test fixture) — tightened anyway |
| 8 | py/incomplete-url-substring-sanitization | `amussis/languages/typescript/tests/smells/test_ts_smell_helpers.py:48` | FALSE POSITIVE (test fixture) — tightened anyway |

Blocking set (#1, #2, #3): all three now fixed in code; none relies on a dismissal. The earlier draft dismissed #1/#3 as "no scanned content ever reaches these helpers" — review showed that was inaccurate (callers interpolated exception text and repair detail at WARNING/ERROR), so the interpolations were removed instead. Revised dismissals (accurate, narrower) are included for #1/#3 as well in case re-scan still flags the generic conduit sinks; they claim only what the evidence supports.

## Fixes applied (uncommitted)

### #2: `amussis/base/log_fallbacks.py::log_best_effort_failure`
- Before: `logger.debug("... %s: %s", action, exc, exc_info=exc)`.
- After: `logger.debug("... %s (%s)", action, type(exc).__name__)` — no message interpolation, no `exc_info`. Verified defect in the first draft: `exc_info=exc` alone reproduces `ValueError: db postgres://u:hunter2-marker@db failed` in formatted output under the production handler; dropped.
- Pin strengthened: `test_log_best_effort_failure_omits_exception_message` asserts `record.exc_info is None`, marker absent from `Formatter().format(record)`, and absent from `caplog.text` (not `getMessage()` only).
- Diagnostic loss accepted and recorded: traceback detail is gone from this helper; action + type name remain. Callers needing the exception keep it themselves.

### #1/#3 callers: exception text → type names at WARNING/ERROR
`engine/_state/persistence.py`, `engine/_plan/persistence.py`, `base/discovery/backup_rotation.py` (`QuarantineMessages.failure` now formats `{error_kind}`):
- `{exc}`/`{ex}`/`{normalize_ex}`/`{backup_ex}`/`{backup_exc}` interpolations in `log_best_effort` (WARNING/ERROR) and `stderr_best_effort` messages replaced with `type(...).__name__` (mirrors the existing `error_kind` pattern in the same files). Sites: state quarantine-rename ERROR; primary/backup load WARNINGs; corrupted/notices; invariants ERROR; plan degraded backup-recovery + fresh-start WARNINGs and stderr twins; dual-failure WARNING; quarantine-copy ERROR templates (state + plan).
- Verified end-to-end: crafted `state.json` with `postgres://u:hunter2-marker@db` as a work-item id loads with `State file load failed ... : JSONDecodeError` / `State file corrupted (JSONDecodeError)` — marker absent from log and stderr. (JSON errors carry position only; schema `ValueError`s carry issue ids/sources — hence type names uniformly.)

### Repair notices: `amussis/base/repair.py::RepairReport.summary()` counts-only
- Before: summary echoed detail keyed by document-controlled strings. Verified leak: crafted issue id rendered as `fields: postgres://u:hunter2-src@db.status` at WARNING; `dimension_coverage.<dimension>`, `runner_usage.<batch>`, dropped/rekeyed ids likewise document-controlled.
- After: counts only (`N rekeyed; N fields fixed; N dropped; N replaced`). `discarded_shape()` (type+count, no content) unchanged; `report.replaced[...]` keys unchanged for programmatic consumers — only the rendered summary stopped echoing them.
- Tradeoff recorded: repair notices no longer name the repaired container in the rendered line (quarantined copy path still printed; document inspectable on disk). 15+ visibility tests updated to assert counts + quarantine + marker absence instead of key names (listed in diff: `test_legacy_meta_container_repair.py`, `test_plan_meta_container_repair.py`, `test_state_shape_repair.py`, `test_review_evidence_schema.py`). An allowlist-of-static-keys alternative was rejected: several key slots (`f"dimension_coverage.{dimension}"` etc.) are fully document-controlled, so the summary cannot distinguish safe from unsafe detail without suppressing dynamic detail anyway.

### #7/#8 test tightening (lossless, stronger)
- TS: `"http://example.com" in result` → exact equality. Rust: substring → exact-line membership.

## Gates (worktree, green)
- `make lint` ✓ · `make typecheck` (608 files, no issues) ✓ · `make arch` (3 contracts kept) ✓ · `make ci-contracts` (10+1) ✓
- Scoped suites: `tests/state/` + `tests/plan/` (1842 passed) + `test_core_direct.py` + rust/TS helpers ✓. One initial failure (`test_review_evidence_schema`) was a visibility assert updated with the counts-only change.

## Per-alert dismissals (exact texts; post via PATCH with `dismissed_reason":"false positive"`)

### #4 — `plugins.py:68` FALSE POSITIVE
> False positive. The tracked values (`pinned`, `actual` from `describe_trusted_plugins`) are SHA-256 hex digests produced by `plugin_digest` (`hashlib.sha256(...).hexdigest()` in `amussis/base/config/trust.py`) — one-way integrity hashes of plugin files that the operator pinned via `amussis plugins trust`, displayed back to that operator by `amussis plugins list` so they can see whether a plugin changed. A SHA-256 digest is not a credential, token, or secret: it is not reversible and carries no authentication value. This is intentional stdout of an explicit operator query, not clear-text logging. No password, key, or scanned-repository secret reaches this print.

### #5 — `plugins.py:71` FALSE POSITIVE
> False positive. Same dataflow as alert #4: `pinned`/`actual` are SHA-256 digests from `plugin_digest`, printed by `amussis plugins list` as integrity pins for operator-approved plugins. Digests are not secrets or credentials and are the intended output of this command. No private data is logged.

### #6 — `trust.py:145` FALSE POSITIVE
> False positive. The logged value is `TRUSTED_PLUGINS_KEY`, the hardcoded constant `"trusted_plugins"` (`amussis/base/config/trust.py:58`) naming the config key being validated — a public literal in this file, not a secret, token, or operator-supplied value. The warning exists so the operator learns their pin table was malformed and is being ignored. Flagged only by sensitive-name heuristics. No credential or private data is logged.

### #7 — `test_support.py:42` FALSE POSITIVE (test fixture)
> False positive (test fixture). The line asserts the Rust comment stripper preserved a string literal in a hardcoded fixture (`"https://example.com" in stripped`). No URL is parsed, validated, fetched, or authorized; `strip_rust_comments` blanks comments in place. The incomplete-url-substring-sanitization pattern (allowlisted URL as substring of an attacker-controlled URL) is absent — both strings are constants in a test. The assertion has been tightened to exact-line membership.

### #8 — `test_ts_smell_helpers.py:48` FALSE POSITIVE (test fixture)
> False positive (test fixture). The line asserts the TypeScript comment stripper preserved `"http://example.com"` inside a string literal over a constant fixture. No URL sanitization, host check, fetch, or authorization occurs; `_strip_ts_comments` only blanks comment text. The heuristic does not fit test assertions over constants. The assertion has been tightened to exact equality.

### #1/#3 fallback texts (use only if re-scan still flags the conduit sinks after fixes)
> The conduit sinks (`stderr_best_effort` print; `logger.log` in `log_best_effort`) render caller-built operator diagnostics about the operator's own `.amussis` state/plan files. All exception interpolations at these callers were replaced with exception type names, and repair summaries render counts only, so no exception message, document key, or scanned content reaches WARNING/ERROR logs or stderr notices. The remaining `message` argument carries file paths, format versions, counts, and type names. Cited sources are test-fixture locals with no production dataflow.

## Cross-cutting notes
- The flagged CodeQL sources for #1/#2/#3 (scanner rule names, fixture literals, test unpacks) never were real flows; the fixes above address the *actual* flows review identified (exception text + repair detail at WARNING/ERROR, `exc_info` at DEBUG). Re-scan may still flag #1/#3 conduits on name-taint through `message` — hence fallback dismissal texts that claim only the verified narrower facts.
- No `codeql` CLI locally; disappearance claims are by code inspection + pins + crafted-payload execution. Recommend branch re-scan after push.
- Nothing committed or pushed.
