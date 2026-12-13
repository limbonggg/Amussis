# w8-harness — remove ALL harness-control integration

Branch `fix/remove-harness-control` in `/home/viclatez/w8-harness`. Uncommitted (architect integrates). No commit, no push, no `amussis scan` against a repo root.

## Outcome

Done. All Hermes control machinery, transition messages, the `directives` command, and the three config keys are removed with a clean cutover (no shims). Gates green; broad sweep green minus the pre-existing PIL scorecard failure.

## Deleted modules

- `amussis/app/commands/helpers/hermes.py` (loopback control-API transport: `hermes_available`, `hermes_get`, `hermes_send_message`, `switch_hermes_model` `/model` interrupt switches, `ensure_hermes_autoreply`, port-file resolution).
- `amussis/app/commands/helpers/transition_messages.py` (`emit_transition_message`: hermes autoreply + model switch + config-driven guidance block re-injected via `print_user_message`).
- `amussis/app/commands/directives.py` (`cmd_directives` show/set/unset; sole purpose was managing `transition_messages`).

## Emit call sites excised (mechanically re-verified; chain-deleted dead plumbing)

Each site dropped only the import + emit; the `reconcile_plan` call itself stays (it persists/logs/prunes lifecycle state in the engine). Dead `transition_phase` tuple elements/fields that only fed the emit were chain-deleted so no caller reads an unread value:

- `plan/override/plan_verbs.py` — reopen: import + emit; `_apply_reopen` return shrunk `(reopened, count, phase)` → `(reopened, count)`; dead `phase` var removed.
- `plan/override/resolve_workflow.py` — `_reconcile_if_queue_drained`: import + emit; now-unused `result` binding dropped.
- `plan/override/skip.py` — skip/unskip/backlog: import + 3 emits; `_apply_skip`/`_apply_unskip`/`_apply_backlog` tuple tails chain-deleted.
- `resolve/living_plan.py` — import + emit; local `transition_phase` removed (reconcile still runs).
- `review/importing/plan_sync.py` — import + emit; `_ImportPlanTransition.transition_phase` field + assignment removed (`reconcile_result` kept — it drives dirty/logging/output).
- `scan/plan_reconcile.py` — import + emit.

Engine boundary kept: `ReconcileResult.lifecycle_phase`/`lifecycle_phase_changed` untouched (persist/log/prune consumers in engine sync pipeline).

## Other call sites excised

- `resolve/messages.py` — `_hermes_reset_and_instruct` (`/reset` interrupt + queued next-task instructions, incl. `_NEXT_TASK_INSTRUCTIONS` which existed only for it) and its call in `print_fixed_next_user_message`. The product-authored `print_user_message` boxes in that function remain.
- `status/flow.py` — `config.hermes_enabled` "Hermes agent mode" banner; the then-dead `config` parameter of `_print_status_warnings` dropped with its sole caller updated.
- `commands/dev.py` — `test-hermes` dispatch + `_cmd_test_hermes` (random-model switch-and-switch-back). `dev workflow` checked: no transition-events dependency (friction metrics over progression log, untouched).
- `cli.py` — `"directives_action"` removed from `_ATTEMPT_SUBCOMMAND_DESTS`.
- `intelligence/review/blind_packet.py` — the three dead NW-3 keys removed from `_BLIND_CONFIG_SCORE_HINT_KEYS` (score-hint set otherwise intact; `redacted_review_config` already drops all operator keys via `OPERATOR_SCOPE_KEYS`).

## Config keys removed

- `base/config/schema.py`: `hermes_enabled`, `hermes_models`, `transition_messages` ConfigKeys + the three `ConfigView` typed accessors. (Schema 29 → 26 keys.)
- `base/config/operator.py`: the three keys + `(NW-3)` comment from `OPERATOR_SCOPE_KEYS` (14 → 11 keys) and their `MIGRATION_REFUSED_REMEDIES` entries. `MIGRATION_REFUSED_KEYS` stays an alias, so refusal scope shrinks atomically with scope.
- `app/commands/config.py`: the three `_SET_REFUSALS` entries. Post-removal `config set/unset hermes_enabled` → unknown-key usage error (exit 2), consistent with any retired key; `_config_unset` operator branch indexes `CONFIG_SCHEMA[key]` only for keys still in `OPERATOR_SCOPE_KEYS`, so no KeyError path opens up.

## Migration behavior (verified, not assumed)

Unknown keys never hard-failed: `ConfigView.from_mapping` drops unknowns, `load_config`'s operator loop iterates only remaining `OPERATOR_SCOPE_KEYS`, `operator_scope_overrides()` filters to remaining keys, and both save doors filter to `OPERATOR_SCOPE_KEYS`. The one real hazard was write-back resurrection: `save_config` strips only `OPERATOR_SCOPE_KEYS`, so a leaked removed key in the loaded dict would be written back into the project file. Therefore exactly the three keys get a silent-drop migration:

- `base/config/operator.py::drop_removed_agent_steering_keys(payload, source=...)` — single shared helper + `REMOVED_AGENT_STEERING_KEYS` constant (exported via `base/config/__init__.py` and `operator.__all__`). Pops the keys, prints one stderr note (`note: removed agent-steering key(s) … ignored (removed in this version)`), deduped once per `(source path, key set)` via `_REMOVED_AGENT_STEERING_NOTED` (same shape as `_OPERATOR_SCOPE_WARNED`/`_CONTAINMENT_WARNED`; reset by `clear_operator_scope_warning_cache_for_tests`). No repeated spam across the ~dozen loads per scan, and no note on the locked write path beyond the first read.
- Applied in `_read_operator_document` (operator file) and in `load_config` (project file, before defaults fill). Loads never rewrite files; the keys leave disk on the next deliberate save through either door.

Pin: `TestRemovedAgentSteeringKeysDropped` in `tests/security/test_operator_scope.py` (2 tests) — project file drops keys + exactly one note + second load silent + `save_config(load_config(...))` written JSON lacks all three keys; operator file likewise incl. `save_operator_config` write-back. Both tests fail if the drop is bypassed (keys would survive in the loaded dict and be resurrected by `save_config`).

## Command surface removed

- `app/commands/directives.py` deleted; parser (`_add_directives_parser` + registration in `parser.py`, re-exports in `parser_groups.py`), registry entry, and `directives_action` attempt dest all removed. `test_every_registered_command_has_a_handler` pins parser↔registry agreement.
- `dev test-hermes` parser + dispatch removed.

## Tests

Deleted outright (every test existed only for the removed machinery):

- `tests/commands/helpers/test_hermes_transport.py` (3)
- `tests/commands/test_transition_messages.py` (13)
- `tests/commands/test_directives_phase_visibility.py` (6 defs, 13 collected incl. 8-phase parametrize)
- `tests/security/test_trust_boundary_operator_scope.py` (13) — all NW-3 hermes/transition/directives pins; surviving equivalent coverage: `test_operator_scope.py` migration-refusal pins + `test_config_cmd` gate-table invariant.

Edited in surviving files:

- `tests/commands/test_config_cmd.py` — undecided-set pin drops the three keys (5 remain: trust_plugins, trusted_plugins, ignore, ignore_metadata, zone_overrides).
- `tests/commands/plan/test_plan_overrides_direct.py` — removed 5 `emit_transition_message` monkeypatch stubs + 4 `("emit", …)` assertions (the tuple-shape change above); target/reconcile assertions kept.
- `tests/commands/scan/reporting/test_agent_context_channels.py` — removed the 2 directives sanitisation tests + helper/imports/docstring mention (14 collected now).
- `tests/security/test_exit_codes_end_to_end.py` — removed `test_exit_2_unknown_directive_phase`; docstring neighbour list updated.
- `tests/review/test_blind_packet_recursive_strip.py` — removed `hermes_models` fixture key (redaction proof unchanged: config still reduces to `{"review_max_age_days": 30}`).
- `tests/commands/test_cli.py` — help-block docstring no longer names `directives` as a formerly-omitted command.
- `tests/security/test_operator_scope.py` — added `TestRemovedAgentSteeringKeysDropped` (+2).

`test_user_message_direct.py` untouched and passing: `print_user_message` is kept intact (product-authored steering boxes in `next/queue_flow`, `next/render`, `next/render_nudges`, triage confirmations, resolve/next-task messages all remain). Only the repo/operator-config-driven injection path died. Review-runner provenance (`runner='claude'` etc.) untouched.

### Collection delta: −46 (evidence)

Collect-only on `amussis/tests/`: HEAD 11454 → worktree 11408 = **−46**.

- Deleted files: 3 + 13 + 13 + 13 = −42
- Surviving-file deletions: channels −2, exit-e2e −1 → −45
- Schema-parametrized accessor cases in unedited `test_config_view_direct.py`: `test_every_schema_key_has_a_typed_accessor` parametrizes over `CONFIG_SCHEMA` (−3 keys) → −48
- New pin: +2 → **−46 net**

No module-level `importorskip`/`skipif`-at-import in any deleted file (verified per file at HEAD) and none in the edited channels file; the one `importorskip` in exit-codes e2e is function-level (`fcntl`, :770 at HEAD) in a surviving test, so collect-only delta equals the JUnit delta for exactly these nodes. Floors dropped by the same 46 in both files together: `dev/collection_baseline.toml` core 12052→12006, full 12061→12015; `dev/expected_skips.toml` `min_collected_core/full` identically. `test_gate_floors_equal_the_checked_in_collection_baseline` passes; no `expected_skips` entry named the deleted modules (verified by grep + the manifest-target test).

## Docs

- `docs/SKILL.md`: "Agent directives" section removed; stamp 33 → **34** (`amussis-skill-version` comment + `SKILL_VERSION` in `app/skill_docs.py` moved together); `make sync-docs` run, `amussis/data/global/SKILL.md` byte-identical (bundled-sync tests pass). Base was v33 → bumped +1 to 34; flag for architect: sibling slices on a v35 base will collide — reconcile to max+1 at integration.
- `reference/cli.md`: `directives` row + subcommand list mention removed.
- `reference/trust.md`: "Fourteen settings" → "Eleven settings"; three hermes/transition rows removed; `directives set` + hermes comment lines removed from the accept-deliberately block; agent-steering refusal sentences removed. Verified programmatically: `len(OPERATOR_SCOPE_KEYS) == 11`, table lists exactly those 11 (ignore/ignore_metadata share one row).
- `dev/ARCHITECTURE.md`: "agent-steering (Hermes enablement/models, transition directives)" clause removed from the operator-scope summary.
- `README.md`: already clean, untouched.
- `CHANGELOG.md` `[Unreleased]` → `### Removed`: BREAKING entry naming the migration impact explicitly (commands gone, keys removed from schema/operator scope, stale configs load with keys dropped + one stderr note, delete the keys from your files, `print_user_message` product boxes unaffected). The Unreleased NW-3 bullet that claimed the three keys "are now operator-scoped" was excised as superseded/self-contradictory (it sits inside `[Unreleased]`, not a past release; no released section exists above it — verified: sole `## ` header is line 6). A second `### Added` at :520 belongs to the same Unreleased block and was left alone.

## Grep sweep — remaining hits, each justified

`grep -ri 'hermes|transition_messages|directives' amussis/ docs/ reference/ dev/ README.md CHANGELOG.md` leaves only:

1. Migration tuple in `base/config/operator.py` (`REMOVED_AGENT_STEERING_KEYS`) — intentional, the silent-drop migration.
2. Regression pin literals in `tests/security/test_operator_scope.py` — intentional (stale-file fixtures).
3. `base/discovery/source.py` `".hermes"` — a default ignored-directory name for source discovery, not harness control. **Kept deliberately**: removing it would start scanning `.hermes/` trees of any scanned repo. Flagged for owner if they want it dropped as a separate decision.
4. Language-scanner uses of the word "directives" (`scanners_directives` Next.js module, C#/Dart/Next.js comments, TS test names) and triage prompt prose ("structured directives") — unrelated framework vocabulary, untouched.
5. `CHANGELOG.md` — the new BREAKING entry plus one unrelated past-release line ("before client or server directives").

No production code references the removed modules/keys/command.

## Gates (run in worktree, final state)

- `make lint` — pass (`ruff check .`)
- `make typecheck` — pass (608 files; note the allowlist does not cover every touched file, lint + tests cover the rest)
- `make arch` — pass (3 contracts kept)
- `make ci-contracts` — pass (10 + 1 lifecycle invariant)
- Scoped suites — 390 passed (operator scope, config cmd, plan overrides, channels, blind packet, CLI, exit codes, user-message direct); bundled-sync + expected-skips 43 passed; pin/config-view/config-cmd/expected-skips 186 passed
- Broad sweep `.venv/bin/python -m pytest -q amussis/tests/` — **11387 passed, 20 skipped, 1 failed**. The single failure is the pre-existing PIL scorecard test (`test_scorecard.py::…test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`), reproduced identically on unmodified HEAD via `git stash` — unrelated to this change.

First broad-sweep run also showed 2 transient failures (`test_queue_headline_agreement`, `test_review_import_queue_reconciliation`) caused by a concurrent `git stash`/pop during that run (registry temporarily reverted mid-run); both pass in isolation and in the clean rerun (12 passed).

## Files changed

43 files, +178/−1485. Deleted: `helpers/hermes.py`, `helpers/transition_messages.py`, `commands/directives.py`, `test_hermes_transport.py`, `test_transition_messages.py`, `test_directives_phase_visibility.py`, `test_trust_boundary_operator_scope.py`. Modified: config schema/operator/load/__init__, config + dev + registry + parser groups + cli.py, status/flow, blind_packet, resolve/messages + living_plan, plan override verbs/resolve_workflow/skip, review plan_sync, scan plan_reconcile, skill_docs + SKILL.md ×2 (docs + bundled), cli.md, trust.md, ARCHITECTURE.md, CHANGELOG.md, collection baseline + expected skips, and 7 test files.

## Residual risk / open questions

- SKILL_VERSION collision: this base was 33 → bumped to 34; sibling slices reporting a v35 base must be reconciled at integration (take max+1, restamp).
- Collection floors were set by collect-only delta arithmetic with the importorskip caveat verified per-file; the architect's full-profile JUnit regeneration (per the `[gate]` comment procedure) should confirm 12006/12015 before release — CI will fail closed if either floor is above the real JUnit count.
- `config set/unset` on the removed keys now returns the generic unknown-key usage error rather than a hermes-specific pointer — intended (clean cutover), noted in the CHANGELOG entry.
- `.hermes` discovery-ignore entry kept (see grep exceptions) — owner call if they want it removed.
