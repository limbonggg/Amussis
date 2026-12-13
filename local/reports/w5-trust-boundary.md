# Wave-5 trust-boundary repair — NW-2 / NW-3

Branch: `fix/trust-boundary` (from `main` 011add7), worktree `/home/viclatez/w5-trust-boundary`.
Not committed/pushed (architect integrates). Convoy reports `convoy-security.md` /
`convoy-reviewsystem.md` were not present in this checkout (`local/reports/` holds only
`convoy-codequality.md`); findings were taken from the assignment text and verified
against source.

## Defect 1 (NW-3): repo-controlled agent injection

`hermes_enabled`, `hermes_models`, `transition_messages` added to
`OPERATOR_SCOPE_KEYS` (`amussis/base/config/operator.py`), with
`MIGRATION_REFUSED_REMEDIES` entries. Because `MIGRATION_REFUSED_KEYS` aliases
the set, project values are now replaced by operator value or schema default on
every `load_config`, `save_config` strips them from project files, and
`config_for_query` drops them from public projections. No legitimate
project-scope use exists: all readers (`hermes_available`, `switch_hermes_model`,
`emit_transition_message`, `status` banner, `dev test-hermes`) steer the
operator's running agent.

Supporting changes:

- `base/config/schema.py`: "(operator scope)" descriptions.
- `app/commands/config.py`: `_SET_REFUSALS` rows for the three keys (refused,
  not attestation-gated — the generic setter refuses dicts anyway, and
  `hermes_enabled` must not be buyable by attestation). `config unset` pops
  operator scope via the existing generic branch. `ATTESTED_OPERATOR_LEVER_KEYS`
  unchanged (no new gated lever).
- `app/commands/directives.py`: `set`/`unset` now write operator scope via
  `mutate_operator_config` (in-tree refusal translated to usage error); runtime
  copy updated in place. `save_config` import kept as a legacy test patch seam.
- `dev.py` / `status/flow.py`: hints now point at the operator config.
- `reference/trust.md`: "Fourteen settings" + three rows + routes.
  `dev/ARCHITECTURE.md`: packet tree + operator-scope summary refreshed.
  `CHANGELOG.md`: two Fixed entries.

## Defect 2 (NW-2): blind packet leak

(a) No-write cutover: verified zero code reads `holistic_packet_*.json`
(grep: only the discarded `_packet_path` in prepare and two existence
assertions in tests). `review --prepare` republishes the *in-memory* packet
as `query.json` via `write_query` (prepare.py `write_query(data)`), never
the on-disk full file, and its provenance check reads blind bytes only.
An in-tree `.amussis/full_packets/` sibling would still be reviewer-readable
(a tree-wide glob finds it), so no sibling location is invented: the full
packet is simply not written. `write_packet_snapshot` /
`write_review_packet_snapshot` now return the single blind `Path`;
`full_packet_path`/`FULL_PACKET_DIR` were removed (never shipped).

(b) Recursive stripping (chosen over allowlist rebuild — safer: an allowlist
would drop future packet sections reviewers legitimately need):
`_strip_score_anchors` walks dicts/lists dropping anchor keys
(`score_snapshot`, `strict_target`, `strict_target_progress`,
`subjective_at_target`, `subjective_defer_meta`, `prepared_packet_contract`,
`blind_packet_path`, + root set) and score-value keys (`strict_score`,
`overall_score`, `verified_strict_score`, `strict_target_score`,
`target_strict_score`, `target_score`) at every depth. Bare `score`/`strict`
keys are kept (existing-issue severity / insight scores are review context,
not scorecard anchors). Config sanitizer also drops the three NW-3 keys.
Workflow rewrite unchanged.

## Evidence

Pre-fix (new pins, 18 collected + isolation import error): 15 failed —
e.g. `assert True is False` (repo `hermes_enabled` honoured),
`anchor keys leaked: ['blind_packet_path', 'prepared_packet_contract',
'score_snapshot', 'strict_target_progress', 'subjective_at_target',
'subjective_defer_meta']`, `score-value keys leaked: ['overall_score',
'strict_score']`. Post-fix: 20 passed.

Adjacent suites (post-cutover): `tests/commands/review/` + `tests/review/`
+ hermetic/config/transition/hermes — 1503 passed; targeted packet/directives/
config/security set — 180 passed. Existing pins updated to the new contract
(`test_gate_table_decides_every_operator_scope_key`,
`test_two_prepares_get_distinct_blind_packets` — asserts zero
`holistic_packet_*.json` anywhere under `.amussis/`;
`test_write_packet_snapshot_redacts_target_from_blind_packet` — no immutable
payload anymore). `ruff check .` clean; `mypy` clean (610 files); `make arch`
3/3 kept. No full suite run (per assignment).

## Files changed

Production: `base/config/operator.py`, `base/config/schema.py`,
`app/commands/config.py`, `app/commands/directives.py`, `app/commands/dev.py`,
`app/commands/status/flow.py`, `app/commands/helpers/hermes.py` (docstring),
`app/commands/review/prepare.py` (single-path unpack),
`intelligence/review/blind_packet.py`, `app/commands/review/packet/build.py`.
(`intelligence/review/runtime/paths.py` and `tests/_hermetic_state.py` net
unchanged: the sibling resolver added mid-work was removed with the cutover.)
Tests: `test_config_cmd.py`,
`test_review_process_guards_prepare_and_packets.py`; new
`tests/security/test_trust_boundary_operator_scope.py` (13),
`tests/review/test_blind_packet_recursive_strip.py` (5),
`tests/commands/review/test_review_packet_isolation.py` (2), plus
`test_directives_phase_visibility.py` / `test_agent_context_channels.py`
stubs retargeted from `save_config` to the operator mutate door.
Docs: `reference/trust.md`, `dev/ARCHITECTURE.md`, `CHANGELOG.md`.

## Rejections / notes

- Allowlist rebuild for (b) rejected as too invasive; recursive strip covers
  every producer section observed (`investigation_batches`, `review_context`,
  `dimension_contexts`, `config`, `prepared_packet_contract`).
- Sibling-dir isolation for (a) rejected on review: any `.amussis/` location
  is inside the scanned tree and reviewer-readable; with zero readers the
  correct fix is not writing the file (also avoids inventing an
  "operator-private" in-tree location).
- `hermes_enabled` via `config set` refused outright (no attestation path):
  steering the running agent is not a scored lever an attestation should buy;
  the operator edits the operator config file, mirroring `trust_plugins`.
- `save_config` import retained in `directives.py` as a patch seam for legacy
  tests (documented inline); production writes go through operator scope.
