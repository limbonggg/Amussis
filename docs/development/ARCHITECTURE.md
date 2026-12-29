# Architecture Record

Hand-maintained internal record under `docs/development/`. The runtime skill
documents `docs/SKILL.md` and `docs/scoring.md` are the **hand-authored
sources** copied verbatim by `make sync-docs` into `amussis/data/global/`,
which is where the package ships them; agents read or copy `SKILL.md` into
their harness's skills directory themselves — Amussis generates nothing and
fetches nothing over the network. This architecture record is contributor
documentation, not a runtime skill document.

Everything below was read out of the code, not decided in advance; §7 names the
checks that fail when it goes stale.

Purpose: answer **"may package X import package Y?"** without reading the whole
tree.

---

## 1. What is enforced, and by what

Five mechanisms, and they do **not** overlap. Do not claim a rule is enforced
because it appears in prose; match it to a row here.

| Mechanism | Command | What it actually enforces | Where |
| --- | --- | --- | --- |
| import-linter | `make arch` | **Three** contracts: runtime may not import `amussis.tests`; `engine` may not import `app`; `intelligence` may not import `app` | `.github/importlinter.ini` |
| arch boundary ratchets | `make tests` (the file is in `pyproject.toml` `testpaths`) | the 7-layer model: no cross-layer runtime cycles, cycle budgets, ≤5 runtime upward edges, per-layer root-edge budgets, entry points pinned at L6 | `tools/arch/test_arch_boundaries.py` |
| facade ratchet | `make tests` (`test_facade_bypass_ratchet`) | private packages are reachable only through their facades, with a baseline that may only shrink | `tools/arch/facade_lint.py`, `facade_baseline.json` |
| module-size ratchet | `make tests` (`test_filesize_ratchet`) | production modules under `amussis/` stay ≤500 physical lines unless grandfathered in a baseline that may only shrink (§4) | `tools/arch/filesize_lint.py`, `filesize_baseline.json` |
| targeted AST boundary tests | `make tests` | **zero tolerance** (no budget) for two specific directions: `engine/detectors/` never imports `amussis.languages`, and `engine/planning/` never imports `amussis.engine._plan` | `amussis/tests/lang/common/test_import_boundaries.py`, `amussis/tests/engine/test_planning_public_contract_direct.py` |

The layer model itself is defined in code, not in this file:
`arch_graph.layer_of()` in `tools/arch/arch_graph.py`.
If this document and that function disagree, **that function wins**.

`make arch` is necessary but not sufficient: it enforces three explicit
import prohibitions, not the seven-layer model, cycle budgets, facades
or module size. Those and the two zero-tolerance directions are held
by pytest through `make tests`.

---

## 2. The layer model

Assignment is mechanical:

| Layer | Packages | `layer_of` rule |
| --- | --- | --- |
| **L0 base** | `amussis.base` and every subpackage (`config/`, `discovery/`, `output/`, `registry/`, `search/`) | `top == "base"` |
| **L1 contracts** | `engine.contracts`, `engine.detectors` | `top == "engine"` and third part in `{detectors, contracts}` |
| **L2 framework** | `languages`, `languages._framework` | `top == "languages"` and (`len < 3` or third part is `_framework`) |
| **L3 plugin** | `languages.<lang>` — 31 packages | every other `languages.*` |
| **L4 engine** | everything else under `engine`: `_concerns`, `_plan`, `_scoring`, `_state`, `_work_queue`, `planning`, `hook_registry`, `plan_ops`, `plan_state`, `plan_triage`, `work_queue` | remaining `top == "engine"` |
| **L5 intelligence** | `intelligence`, `intelligence.narrative`, `intelligence.review`, `intelligence.integrity` | `top == "intelligence"` |
| **L6 app** | `app`, `app.cli_support`, `app.commands`, `app.output`, plus `cli.py` and `__main__.py` | `top == "app"`, or module in `ENTRY_MODULES` |
| **ROOT** *(unplaced, not a layer)* | `state`, `state_ops`, `state_io`, `state_scoring`, `state_score_snapshot`, `conftest`, and any module the model does not recognise | `ROOT = 99` sentinel |
| **outside the model** | `amussis.data`, `amussis.tests` | in `arch_graph.EXCLUDE_DIRS`; not in the graph |

Four notes that are easy to get wrong:

* **The unit is the direct child of `engine/` (and of `amussis/`).** Nested
  subpackages inherit their parent's layer — `_plan/sync`, `_plan/triage`,
  `_scoring/policy`, `detectors/security` and the rest add no layer of their
  own. The two exceptions a reader must know are named where they matter:
  `_plan/lifecycle` is facade-exempt (§4) and `_scoring/policy` is no longer imported by plugin
  registration: the framework publishes detector metadata at L0 and the
  policy table derives policies from it through a registration callback
  (the cli entry point guarantees the callback is subscribed).
* **`amussis/data/` and `amussis/tests/` are outside the model**, not
  unplaced-and-forgotten: both are in `arch_graph.EXCLUDE_DIRS`, so neither
  appears in the import graph at all. `data/global/*.md` is the bundled copy
  of the hand-authored runtime docs (`docs/SKILL.md`, `docs/scoring.md`) (`make sync-docs`);
  `tests/` is the test tree and is the one target the import-linter forbids —
  no runtime layer may import `amussis.tests`.
* `languages/framework.py` is a **module**, not the `_framework` package, so the
  model files it at **L3**, not L2. It is the public runtime facade that
  re-exports from `languages._framework`; plugin authors keep importing
  `_framework` internals.
* `ROOT` means "the model does not place this", **not** "L6". The five `state*`
  shims are imported by L0, L2, L3 and L5, so calling them app-layer would
  launder real violations. Edges into them are budgeted per source layer
  instead (`MAX_ROOT_EDGES`).

### The direction rule

> A package may import only from layers **below or equal to** its own.
> An edge where the target layer is strictly higher is an *upward edge*.

Runtime upward edges are capped at **5** (`MAX_RUNTIME_UPWARD_EDGES`), with a
per-target breakdown in `RUNTIME_UPWARD_BY_TARGET`. The ratchet may only shrink.

### Decision table

Read down the "may import" column; anything else is a violation unless it is one
of the 5 pinned edges in §3.

| Source layer | May import | Must not import |
| --- | --- | --- |
| L0 `base` | `base.*`, stdlib | `engine.*`, `languages.*`, `intelligence.*`, `app.*` |
| L1 `engine.contracts` / `engine.detectors` | L0, L1 | `engine` (L4) — except the 1 pinned `hook_registry` edge; `intelligence.*` — except the 1 pinned lazy edge in §3; neither package imports `languages.*`, and for `detectors/` that is a zero-tolerance AST test, not a budget |
| L2 `languages/_framework` | L0, L1, L2 | L3 plugins, L4 engine — the L2→L4 registration→policy reach was inverted (policies derive from L0 metadata through a registration callback); the `_state.filtering` ceiling is currently all headroom, 0 measured upward — except 1 pinned L2→L3 edge (`languages/__init__.py` → `languages.framework`). Schema-read traffic routes through the L1 contracts ports, so no L2 module reaches outward for a state shape |
| L3 `languages/<lang>` | L0, L1, L2 | L4 engine — except the 0 measured upward edges today (the `filtering` ceiling below is headroom, not measured use; persisted shapes come from the contracts ports) |
| L4 `engine` | L0–L4 | L5 intelligence — except 1 pinned edge into `intelligence.review.dimensions.data`; L6 app |
| L5 `intelligence` | L0–L5 | L6 app |
| L6 `app` | everything | `amussis.tests` (import-linter) |
| ROOT shims | anything (they are wiring) | — (edges *into* them are budgeted) |

Inside a layer there is no direction rule — `engine/_state`, `engine/_plan` and
`engine/_scoring` are one cluster by design (see §6).

---

## 3. Budgeted exceptions and measured graph state

`python tools/arch/arch_graph.py --scope runtime` prints the measurements;
budgets are ceilings, not required counts. Current measurements (the exact
command is `python tools/arch/arch_graph.py --scope runtime`, and the count
below is that runtime-scope measurement): **4**
runtime upward edges against the **5** ceiling, **0** cross-layer runtime
SCCs, and 1 runtime SCC holding 3 modules (largest 3).

| Target | Ceiling | Why the direction is allowed |
| --- | --- | --- |
| `engine.hook_registry` | 1 | the test-coverage detector resolves language hooks through the documented seam; registration lives in the language framework, not here |
| `intelligence.review.dimensions.data` | 2 | dimension payload loading from `engine.contracts` and `_scoring` |
| `intelligence.integrity` | 1 | headroom; 0 measured upward edges today |
| `languages.framework` | 1 | `languages/__init__.py` (L2) imports the L3-filed facade module |

The former `_state.filtering` ceiling (17) is now all headroom with 0
measured use: issue construction reads through
`engine.contracts.issues`, and the persisted-state shapes live in the
L1 contracts ports (`state_types`, `state_reads`, `coverage_types`,
`plan_types`, `plan_annotations`), so no inner layer reaches outward
for schema data any more. The `hook_registry` ceiling is 1 (only the
detector language-loader still crosses).

Root edges (`MAX_ROOT_EDGES`, runtime scope) — edges whose *target* is an
unplaced `state*` shim, keyed by source layer. The first five columns are the
pinned **ceilings**. Measured budgeted sources are at or below the ceilings
(L0, L2 and L3 currently measure 0; L4 measures 7 against its ceiling of 7;
the engine-local `engine.state_api` door imports only
`engine._state`/`engine._scoring` internals, so engine consumers of score
getters pay no root edge); L6-to-root
and root-to-root edges are deliberately unbudgeted. The L5 ceiling moved
13 → 16 in cycle 8 as a deliberate direction change: intelligence/review
narrative callers now import the sanctioned root state facades (`state_ops`,
`state_scoring`) instead of private `engine._scoring`/`engine._state`
internals — facade bypasses shrank (state 331 → 323, scoring 50 → 46) while
the sanctioned-facade edge budget grew. A later facade pass moved the
remaining intelligence consumers off private `engine._state`/`engine._scoring`
imports entirely (state 259 → 178, scoring 46 → 28) by extending the
engine-local `engine.state_api` door, which is registered as a facade for
both rules; files that already import a root door keep using their root
door, and files with no root edge route through `state_api`, so the L5
root-edge ceiling did not move.

| | L0 base | L2 framework | L3 plugin | L4 engine | L5 intelligence | L6 app | root |
| --- | --- | --- | --- | --- | --- | --- | --- |
| budget (ceiling) | 1 | 10 | 13 | 7 | 16 | — | — |
| measured now (integrated stack) | 0 | 0 | 0 | 7 | 15 | 186 | 7 |

On this branch alone the same runtime measurement has L6 app = 175 root
edges; the integrated stack adds the engine, intelligence, app, and language
branches and measures 186.

The name-level surface behind those edges is pinned separately:
`tools/arch/test_state_umbrella_ratchet.py` freezes every shim's `__all__`
(the umbrella at 25 names) and the set of runtime importers of the frozen
umbrella (25 pairs) exactly: adding an export or a new umbrella importer
fails, and removing a name or migrating a pair fails until the baseline is
updated in the same change.

L6 and root-to-root edges are measured and printed but deliberately unbudgeted:
the app layer wiring state is the designed direction, and budgeting it would
make every new command a policy edit. `"root"` is in
`UNBUDGETED_ROOT_SOURCES` for the same reason — a shim importing a shim is not a
layering decision.

Cycles, measured on the integrated stack (`arch_graph.py --show-sccs`): **runtime**
scope holds 1 SCC of 3 modules (the `_framework` frameworks trio) against
the budget of 3 (`MAX_RUNTIME_MODULES_IN_CYCLES` / `MAX_RUNTIME_LARGEST_SCC`),
with **0** cross-layer modules. The **all** scope (annotations included)
holds 12 intra-layer SCCs totalling 61 modules (largest 30, engine state/plan boundary cluster)
(this branch alone: 10 SCCs totalling 55 modules, largest 29),
still **0 cross-layer**. The former large annotation-only cross-layer
cycle — it ran through `TYPE_CHECKING` imports of the scan-coverage record
from the language framework, which is persisted data, not framework
machinery — is gone: the record is defined once in
`engine.contracts.coverage_types` and both sides read it there. The
cross-layer cycle budget is therefore **0**
(`MAX_STATIC_CROSS_LAYER_MODULES`): any future cross-layer cycle,
runtime or type-only, fails `test_all_scope_cycle_ratchet`. The remaining
intra-layer cycles are layer-local, but the all-scope cycle set did change
with this refactor: the pre-refactor base measured 7 SCCs totalling 42 modules
(largest 23), while the integrated stack measures 12 SCCs totalling 61 modules
(largest 30). `module+tc` scope shows 9 intra-layer SCCs totalling 20 modules
(largest 3) with no engine (`_state`/`_plan`/`_scoring`) participation
(this branch alone: 7 SCCs totalling 15 modules, largest 3).

---

## 4. Facade and private-package convention

A leading underscore means "internal to this package's owner". A public module
beside it is the only sanctioned entry point, and the ratchet proves it: if a
test does not fail when an outsider imports the private package, the facade is
not real.

| Private package | Public facade | Rule | Budget |
| --- | --- | --- | --- |
| `engine._work_queue` | `engine.work_queue` | enforced, migrated; nothing exempt | **0 bypass pairs** |
| `engine._concerns` | `engine.concerns` | enforced, migrated; nothing exempt | **0 bypass pairs** |
| `engine._plan` | `engine.plan_state`, `engine.plan_ops`, `engine.plan_triage` | enforced, may only shrink; `_plan.lifecycle` is **exempt** (shared phase derivation, direct import intended); app/cli and engine-internal callers route through the facades; the single pinned pair is `_state.recovery` → skip-policy (cycle-safe) | 2 bypass pairs |
| `engine._state` | `state`, `state_io`, `state_ops`, `state_scoring`, `state_score_snapshot`, `engine.state_api` | enforced, may only shrink; nothing exempt | 12 bypass pairs |
| `engine._scoring` | `state_scoring`, `engine.state_api`, `engine.potential_api` | enforced, may only shrink; nothing exempt | 25 bypass pairs |
| `languages._framework` | `languages.framework` | enforced, may only shrink; the 31 L3 plugin packages are **exempt** (they build on the framework by design); app/engine/intelligence route fully through the facade | **0 bypass pairs** |

Those numbers are the pinned baselines in `facade_baseline.json`;
`facade_lint.py --check` prints the current count beside each one and fails on
growth. Read the command, not this table, for today's measurement.

"Bypass pairs" are `importer -> target` symbol references, not files: a
`from x import a, b` statement produces three pairs. Only growth fails; removing
a pair passes and prints a hint to re-baseline.

`engine.planning` is a public package, not a facade: it owns read-only plan
rendering and selection (`generate_plan_md`, `get_next_item`,
`get_next_items`); scan issue generation lives in `engine/scan.py`, queue
builders in `engine/_work_queue/plan_policy.py`, and scorecard projection in
`engine/scorecard/`.

The root `state*` shims themselves are pinned by name, not only by edge
budget: the umbrella `amussis.state` re-exports only the 25 names with live
importers (see `state_umbrella_baseline.json`); every other canonical-door
name is reached through its door (`state_io`, `state_ops`, `state_scoring`,
`state_score_snapshot`) or, inside the engine, through `engine.state_api`.

**Module size.** The ≤500-line convention for production modules (the
structural-split guidance in `AGENTS.md`) is enforced the same way:
`tools/arch/filesize_lint.py` measures total physical lines
(`splitlines()` length, comments and blanks included — the simplest
honest measure, matching what `wc -l` cites) over `*.py` under
`amussis/` excluding any `tests`/`data`/`__pycache__` path component.
Modules over 500 lines are violations unless grandfathered in
`filesize_baseline.json` at or below their recorded size: a new
oversized module fails, a grandfathered module that grows past its
recorded size fails, and a baseline entry whose file dropped to ≤500
(or disappeared) is stale and fails until the baseline is regenerated
— the two-way discipline of the expected-skip manifest. Regenerate
with `python tools/arch/filesize_lint.py --write-baseline` and review
the diff; the entry count is pinned at 41 (`MAX_BASELINE_FILES` in
`test_filesize_ratchet.py`) and may only shrink as modules are split,
and each file's recorded size is pinned by a per-file ceiling
(`MAX_BASELINE_LINES`, the analogue of the facade `MAX_BASELINE_PAIRS`)
so regeneration alone can never legitimize growth — raising a
recorded size requires editing the pin in the same change.

---

## 5. Where state lives, and what it guarantees

Everything the tool remembers is under `.amussis/` at the project root
(`get_state_dir()` = `get_project_root() / ".amussis"`).

| Path | Owner | Contents |
| --- | --- | --- |
| `state.json` | `engine/_state/schema.py` (`CURRENT_VERSION = 7`) | work items, scores, per-language scan metadata, and the embedded plan (`PLAN_VERSION = 8`; shapes in `engine/contracts/plan_types.py`) — one project-wide file for every language; legacy `state-<lang>.json` files consolidate into it on load and stay addressable when named explicitly with `--state`; legacy `plan.json` folds into it on load and archives to `plan.json.pre-v7` after the first unified write |
| `foo.db` (companion to `foo.json`; default `.amussis/state.db`) | `engine/_state/sqlite_store.py` | opt-in SQLite WAL state backend storing normalized indexed `work_items`, `scan_history`, and `dimension_scores` tables alongside lossless JSON payloads; auto-detected on load/save when present and owned by Amussis, managed via `amussis state {migrate,stats,verify}` or `AMUSSIS_STATE_BACKEND=sqlite` |
| `state.json.bak` | `engine/_state/persistence.py` | previous good copy, rotated once per transaction |
| `state.json.lock` | same | advisory lock held across read-modify-write; the one lock serializes every language and the plan |
| `cache.json` | `engine/_state/persistence.py` | detector caches with lang-keyed payloads (per-function metadata, near pairs, boilerplate samples, security entries) beside the state file, written under the same lock; per-language fingerprints, atomic but not fsynced, safe to delete |
| `plan.json` | legacy input only | ordered queue, overrides, clusters, triage state from pre-v7 checkouts; folded into `state.json` on load and archived after the first unified write |
| `plan.json.bak`, `plan.lock` | legacy artifacts | pre-v7 backups and locks; unified writes use `state.json.bak` and `state.json.lock` |
| `config.json` (+ `.json.bak`) | `base/config/` | project config; corrupt primary falls back to the backup |
| `plugins/` | `app/commands/plugins.py` | repo-supplied plugins, trusted per file by sha256 |
| `review_packets/` (incl. `review_packet_blind_<run-identity>.json`), legacy `subagents/` and `external_review_sessions/` | `intelligence/review/runtime/paths.py` | review artifacts; each `review --prepare` run owns its blind packet, and the path is published in `query.json` rather than guessed. Only the blind packet is written to disk — the full score-carrying packet has no on-disk reader (`review --prepare` republishes the in-memory packet as `query.json`) and is never written beside it. The legacy `subagents/` and `external_review_sessions/` trees stay resolvable for existing checkouts but no command writes them any more |
| `progression.jsonl` | `engine/_state/progression.py` | append-only score history |
| `project_policy.json`, `query.json` | `engine/_plan/policy/project.py`, `base/search/query_paths.py` | derived policy snapshot, saved search |

Operator configuration lives **outside** the project
(`~/.config/amussis/config.json`, `%APPDATA%\amussis\config.json`,
override `AMUSSIS_OPERATOR_CONFIG`) because `OPERATOR_SCOPE_KEYS` in
`base/config/operator.py` decides what the tool *does* rather than what it
reports: plugin trust, exclusions, score target, badge destination, issue
suppression, zone overrides, bandit skips, and structural thresholds.

`config migrate --operator-scope` reports those keys when a repo ships them and
refuses **all** of them (`MIGRATION_REFUSED_KEYS` is the same object, so any
newly added key inherits the refusal): a bulk copy of repo-supplied values is not a
deliberate act for any of them, and the grant has to go through the per-key route
`MIGRATION_REFUSED_REMEDIES` names. `config set` is deny-by-default inside
operator scope too — a key with no row in `_OPERATOR_LEVER_GATES` and no row in
`_SET_REFUSALS` is refused rather than written ungated.

`zone_overrides` is operator-scoped but project-scoped in value. Its v2 envelope
stores `{version, projects: {resolved_project_root: {rel_path: zone}}, global:
{rel_path: zone}}`; `operator_scope_overrides()` projects the current project's
bucket over the global map into the flat view scan and review consume. Legacy
flat entries stay global until an operator adopts or removes them per file.

Two flag surfaces cross the project boundary. `--state <file>` is a **write
door**, not a pointer: the file is loaded, repaired on load, moved aside on a
parse failure and overwritten in place. Its gate (`is_addressable_state_path`
in `engine/_state/persistence.py`) requires both conjuncts — a state-shaped
name AND a `.amussis` ancestor — judged once on the resolved path and
failing closed when the path cannot resolve; `refuse_state_path_outside_project`
accepts it or an in-project path, nothing else. `--path <dir>` changes what is
read, never where results are written, and the target check
(`refuse_target_outside_state_root`) defers only to a `--state` that is itself
outside the active project — a local one keeps the check live.

Finding-removing zone changes take the judgment attestation
(`app/commands/zone.py`): the gated set is `FINDING_REMOVING_ZONE_VALUES`,
derived at import from `ZONE_POLICIES` via `zone_removes_findings`
(`engine/contracts/zones.py`) so the gate, the `--attest` help text and the
audit row name the same set — `production` alone removes nothing. Corruption
quarantine has one owner too: `quarantine_copy` in
`base/discovery/file_paths.py` (copy-not-rename, no-follow writes,
collision-safe `.bak<N>` names). The state and plan loaders delegate through
`base/discovery/backup_rotation.py` (single-sourced rotation mechanics —
parse guard, atomic backup write, fail-closed rotation — parameterized by
predicate and label because L0 holds no product knowledge); the config
loader uses the primitive directly.

### Guarantees

1. **No torn document reads.** Every *document* write — state, plan, config,
   packets — is temp-file-in-the-same-directory + `os.replace`
   (`safe_write_text`), so a reader sees the old file or the new one, never half
   of each. `progression.jsonl` is the exception by design: it is append-only
   under its own advisory lock (`append_progression_event`), and the reader
   skips an unparseable or non-object line, which is why an interrupted append
   loses one event rather than the log. Its periodic trim takes the same lock
   and rewrites through `safe_write_text`, so while both sides hold the lock it
   can neither drop a concurrent append nor truncate the log mid-write; the
   documented lockless fallback append (lock-acquisition timeout) is the one
   exception.
2. **Crash durability for the artifacts you cannot regenerate.** State and plan
   are written with `durable=True`: fsync the temp file, rename, then fsync the
   directory on POSIX (`fsync_dir` is a no-op on Windows, where `os.replace`
   ordering is the platform's job). Reports and caches skip the fsync on
   purpose. `config.json` is the middle case — atomic rename and a `.json.bak`
   copy, but no fsync and no lock, because losing a config write means re-running
   one `config set`.
3. **The previous good copy survives.** `.json.bak` is refreshed at most once
   per logical transaction; later writes in the same transaction pass
   `rotate_backup=False` so the backup holds the pre-transaction document.
4. **Concurrent writers cannot lose an update.** `mutate_state` and
   `mutate_plan` take the same exclusive advisory lock (`flock` /
   `msvcrt.locking`, non-blocking with a 30 s deadline) and reload from disk
   inside the lock. `mutate_state` additionally skips the write entirely when
   the serialized document is already on disk, so a no-op mutation cannot
   rotate `state.json.bak` off the copy worth keeping; `mutate_plan` always
   writes (it re-validates and re-stamps `updated`).
   `mutate_state_and_plan` is one transaction over the same document: one lock,
   one write, no two-file rollback. The state lock is not reentrant; a mutator
   must not call another write door. `plan_lock` is a one-way reentrant
   wrapper: it re-enters when the caller already holds the state lock, but a
   state door called while only `plan_lock` is held still contends on the same
   lock.
5. **Corruption is survivable, in this order** (`load_state`): parse →
   fall back to `.json.bak` → quarantine the corrupt primary so the next write
   cannot be the last place it existed → repair a repairable document (keeping a
   pre-repair copy) → only an unparseable document with no usable backup yields
   `empty_state()`. A **newer-than-supported** version loads read-only instead
   of being downgraded and written back.
6. **The plan can rebuild the state.** When the state file is missing or
   unreadable, `_reconstruct_from_saved_plan_if_available` rebuilds it from the
   embedded plan, a legacy `plan.json`, or its `plan.json.pre-v7` archive.
7. **Plan writes are validated, not just serialized.** `save_plan` normalizes
   defaults, stamps `updated`, and calls `validate_plan` before touching disk;
   embedded plan validation runs on every state load, and on load
   `ensure_plan_defaults` upgrades a legacy payload in place to v8
   (`schema/version_upgrades.py`); a newer-than-supported version warns and
   degrades rather than being overwritten.
8. **A write does not change the file's permissions.** `mkstemp` creates the
   temp file 0600 and `os.replace` carries that mode onto the destination, so
   both primitives `chmod` the temp to the *destination's* existing mode before
   renaming (`_destination_mode`). A new file gets `0666 & ~umask` — what a
   plain `open(..., "w")` would have produced. Without this, a fixer rewriting
   a 0644 source file left it 0600 and `move` did the same to every file it
   relocated. The `chmod` targets the temp path, never the destination, so it
   cannot follow a symlink and defeat the rename's whole purpose.

The schema implementations are `engine/_state/schema.py` and
`engine/_plan/schema/` (defaults, repair, validation, migrations —
persistence-internal). The document shapes consumers read live in the
L1 contracts ports: `engine/contracts/state_types.py`
(`StateModel`/`ScanDiff` + nested records), `state_reads.py`
(`work_items_of`, scan-source helpers), `coverage_types.py`
(scan-coverage records), `issues.py` (work-item taxonomy), and
`plan_types.py` / `plan_annotations.py` for the plan document.
Inside the engine, `engine.state_api` is the umbrella door over these
ports plus the score-snapshot reads; the root `state*` shims remain
the operator-facing doors.
`amussis/state_io.py` (persistence + schema) and
`amussis/state_scoring.py` (score-only) are the public facades;
`amussis/state.py` is a frozen legacy re-export surface over the canonical
state doors `state_io.py`, `state_ops.py` and `state_score_snapshot.py`
(explicit names — it may only shrink, never grow; the pinned 25-name
surface and its importer pairs live in
`tools/arch/state_umbrella_baseline.json`).
Command modules do not introduce ad-hoc persisted fields.

---

## 6. The pipeline: detectors → scoring → triage → queue

```
scan ─→ generate_issues ─→ merge_scan ─→ recompute_stats ─→ save_state ─→ reconcile_plan
         (scan)             (_state/merge)  (_scoring/state_integration)         (_plan/sync)
                                                                                    │
review ─→ prepare packets ─→ external reviewing agent ─→ import ─→ merge_scan ─────┤
         (intelligence/review)                                                        │
                                                                                    ▼
next  ←── build_work_queue ←── state.json (work items + plan) ←── triage (engine/_plan/triage)
         (_work_queue/core)                                    (+ app command adapters)
```

* **Detect.** `engine/scan.py::generate_issues` runs a language's
  `LangRun` phases: extractors → detectors → normalization. Detectors are
  data-in/data-out and live at L1; language knowledge lives at L3.
* **Merge.** `engine/_state/merge.py::merge_scan` upserts findings into
  `state["work_items"]`, holds disappearances behind the suspect guard, applies
  semantic corrections, and marks subjective assessments stale when mechanical
  findings changed. Scoping is by `lang` + `scan_path`: a Python scan never
  resolves TS findings. Lang scoping is total: a record naming another
  language — or no language at all — is skipped by a lang-scoped scan
  (`DetectorMeta` carries no lang, so no owning language can be derived for
  a lang-less legacy record; production records are lang-stamped at scan
  time). The suspect guard is detector-granular when seeding, but its
  exemptions are record-granular: a mixed-origin detector (e.g. `concerns`,
  whose confirmed verdicts are import-origin and unconfirmed scan-origin)
  holds only its import-origin records behind the wall, while scan-origin
  records resolve on confirmed-detector evidence. Partial-scan potentials
  only grow (`_merge_scan_inputs` keeps the per-detector `max` until a
  full-scope scan re-measures), so partial-only workflows accumulate stale
  denominators indefinitely; conversely a full scan wholesale-replaces
  `potentials[lang]`, dropping clean-zero denominators in the same merge
  that `scan_absent`-resolves their findings. Clean-zero carryover is
  evidence-bounded: it confirms only globally registered ids, intersected
  with `MergeScanOptions.declared_detectors` when the caller supplies this
  scan's phase set (scan-side plumbing of the declared set, and the
  label-fallback crash arm where a phase without `detector_ids` records
  reduced coverage under its label, remain open;
  `amussis/tests/commands/scan/test_scan_declared_detectors.py` pins the
  current fallback behavior).
* **Score.** `engine/_scoring/state_integration.py::recompute_stats` is called
  by the merge/resolution/persistence paths — *state persistence calls scoring,
  never the reverse*. `engine/_state/__init__.py::_recompute_stats` is a lazy
  wrapper that exists only to keep that call out of the import-time cycle.
  Scoring computes lenient, strict and verified-strict modes from
  `_scoring/results/core.py` against policies registered in
  `_scoring/policy/core.py`.
* **Persist, then reconcile.** `app/commands/scan/workflow_reporting.py` —
  re-exported through `app/commands/scan/workflow.py` — saves the raw merge
  *before* plan reconciliation, so reopens and resolution evidence survive
  even if reconciliation rewrites state. `reconcile_plan_post_scan` then syncs
  queue, clusters, lifecycle phase and start scores.
* **Review.** `intelligence/review` builds packets and prompts; no LLM call
  happens in this package. `amussis review --prepare` writes `query.json` plus
  a blind packet, a reviewing agent of your choice returns `issues.json`, and
  `amussis review --import` feeds it through the same `merge_scan` door. The
  external-runner subprocess layer was removed; a pi-first rebuild is planned.
* **Triage.** `engine/_plan/triage/` owns the domain: prompts, playbook,
  protection, snapshots, stage records, evidence parsing, reflect/backlog
  validation, and enrich/sense-check executor-readiness checks.
  `app/commands/plan/triage/` owns command routing, argparse-facing
  orchestration, confirmations, display, and the deterministic per-stage
  prompt builders (`prompts/`). Triage writes clusters,
  overrides and queue order into the embedded plan in `state.json`; `next` then
  renders the projection:
  `app/commands/next/cmd.py` → `engine/_work_queue/plan_policy.py::build_execution_queue`
  → `engine/_work_queue/core.py::build_work_queue`.

---

## 7. What keeps this file honest

| Claim in this file | Fails when stale because |
| --- | --- |
| layer membership per package | nothing checks this *document*. A new `engine/*` or `languages/*` package is classified automatically and its edges count against the budgets; a new **top-level** package is ROOT as a *source*, which no ratchet sees — placing it is a review-time obligation, and `test_entry_points_are_l6_and_root_still_means_unplaced` only pins `layer_of` |
| ≤5 upward edges / 0 cross-layer runtime cycles | `test_runtime_upward_edge_ratchet`, `test_runtime_scope_has_no_cross_layer_import_cycles` |
| facade budgets | `test_facade_bypass_ratchet` (`facade_lint.py --check`) |
| ≤500-line production modules / module-size baseline | `test_filesize_ratchet` (`filesize_lint.py --check`); count pinned by `test_filesize_baseline_size_does_not_grow` |
| three import-linter contracts (runtime ↛ tests, engine ↛ app, intelligence ↛ app) | `make arch` |
| `detectors/` never imports `languages/`; `planning/` never imports `_plan/` | `test_detectors_layer_does_not_import_lang_layer`, `test_planning_avoids_private_plan_imports` (AST scans, zero tolerance) |
| 31 language plugins (3 deep + 5 standard + 23 adapters) | `test_lang_manifest_matches_registry` compares `LANG_NAMES` against the live registry |
| `docs/SKILL.md` and `docs/scoring.md` are hand-authored runtime docs bundled into `data/global/` | `amussis/tests/commands/test_bundled_sync.py` |

Nothing pins the prose. When a ratchet budget changes, update this file in the
same change — a stale map is worse than no map, because it is believed.

---

## 8. Release capabilities and roadmap

Capabilities added in this release build on the seven-layer boundary model
without relaxing any ratchet in §1–§4:

* **GIL-aware deterministic phase execution.** `engine/scan.py` runs
  `parallel_safe` detector phases sequentially by default while the
  interpreter holds the GIL (an effective default of one worker), and on
  free-threaded Python defaults to a bounded worker pool of
  `min(4, max(1, cpu_count))` workers. `AMUSSIS_SCAN_WORKERS` overrides the
  default (`1` forces sequential execution). Phases are backed by a
  thread-safe `FileTextCache`, and results are folded back in deterministic
  phase order so issue IDs, potentials, and scores are independent of thread
  scheduling.
* **First-class SQLite WAL state backend & compact JSON mode.** Alongside the
  default `state.json` persistence path (§5), persistence supports an opt-in
  ACID SQLite WAL companion database (`foo.json -> foo.db`; default
  `.amussis/state.db`), managed via `amussis state {migrate,stats,verify}` or
  `AMUSSIS_STATE_BACKEND=sqlite` and auto-detected on load/save only when owned
  by Amussis, for atomic transactional state updates. A compact JSON serializer
  (`AMUSSIS_COMPACT_STATE=1`) reduces on-disk footprint and serialization
  overhead for large repositories.
* **Typed frozen boundary contracts.** Cross-layer state consumers can read
  through immutable, typed boundary views
  (`amussis.engine.contracts.state_boundary.StateSnapshotView`) at L1 instead
  of mutating raw state dictionaries across package seams.
* **Operator-scoped review integrity & pinned dimension overlays.** Blind
  review packet signing uses an operator-scoped HMAC anchor key stored outside
  the repository (`amussis review --init-key`, `0600` permissions, or
  `AMUSSIS_REVIEW_ANCHOR_KEY`), keeping signing secrets out of scanned working
  trees. Project-local custom review dimensions (`.amussis/dimensions.json`)
  are fail-closed until explicitly SHA-256 pinned into operator config via
  `amussis review --trust-dimensions <path>`.
* **Explicit language integration tiers.** Language plugins declare an
  explicit integration tier (`deep`, `standard`, or `adapter`) surfaced by
  `amussis langs`, making AST/semantic depth versus generic or external-adapter
  coverage visible without inspecting plugin internals.
* **Policy-as-code gating, trend analytics, and public plugin SDK.**
  `amussis gate` (`engine/gate.py`), `amussis trend` (`engine/trend.py`), and
  the zero-dependency `amussis.sdk` (`SDK_API_VERSION = "0.1.2"`, with
  fail-closed `importlib.metadata.entry_points` discovery for
  `amussis.detectors` and `amussis.languages`) provide stable 0.1.2 building
  blocks backed by `StateSnapshotView`.
* **Opt-in `AMUSSIS_WORKFLOW_MODE=direct` runtime bypass.**
  `app/commands/helpers/workflow_mode.py` codifies two workflow modes —
  `direct` (`amussis scan -> amussis next -> amussis plan resolve`) and
  `triage`. `resolve_workflow_mode()` returns `"triage"` by default, keeping
  optional triage-stage ceremony guardrails in `guardrails.py` active;
  `AMUSSIS_WORKFLOW_MODE=triage` explicitly keeps the default, while
  `AMUSSIS_WORKFLOW_MODE=direct` is the explicit opt-in runtime bypass that
  skips those gates.

### Deprecation & Extraction Roadmap

The following legacy surfaces remain in place for v0.1 compatibility and are
scheduled for retirement or extraction in a future release once the full CI
deprecation window completes:

1. **Retire pre-v7 state/plan migration shims.** Remove legacy
   `state-<lang>.json` consolidation paths, standalone `plan.json` /
   `plan.json.pre-v7` fold-in loaders, and pre-v7 schema upgrade ladders once
   unified v7 `state.json` (and opt-in `state.db`) checkouts are universal.
2. **Remove the root `amussis/state.py` compat shim.** Finish migrating
   remaining test/runtime imports onto the canonical doors (`state_io`,
   `state_ops`, `state_scoring`, `state_score_snapshot`, and `engine.state_api`)
   and delete the frozen umbrella module along with
   `state_umbrella_baseline.json`.
3. **Extract optional 7-stage `triage/` into an opt-in package.** Decouple the
   multi-stage triage engine (`engine/_plan/triage/`) and its command adapters
   (`app/commands/plan/triage/`) from the core `direct` workflow into an
   opt-in extension package once the CI deprecation window completes.

### Open compatibility decisions

Deferred compatibility work is recorded here with an owner and a status so a
review decision is not silently dropped. Counts below are live tool output at
the time of writing; re-run the command for today's measurement.

**D-04 -- root `amussis/state.py` umbrella shim (open, retained).**
Owner: Amussis architecture, enforced by
`tools/arch/test_state_umbrella_ratchet.py`. Current status: the module is
frozen at 25 exports and `state_umbrella_baseline.json` pins 25 runtime
importer-to-name pairs (`python tools/arch/state_umbrella_lint.py --check`
prints `state umbrella ratchet ok: 25 umbrella exports, 25 umbrella pairs`).
The test tree still imports the umbrella 109 times across 83 files
(`grep -rnE '(from amussis\.state import\b|from amussis import state\b|import amussis\.state\b)' amussis/tests --include=*.py | wc -l`;
`-l` instead of `-n` counts the 83 files). A looser pattern without the word
boundary also matches the canonical `state_*` doors and over-counts.
It remains because it is the long-standing `from amussis import state` path
and the ratchet already forbids growth; deleting it now breaks test and
downstream imports for no functional gain. Retirement plan (roadmap item 2):
migrate the test-tree imports to the canonical doors (`state_io`,
`state_ops`, `state_scoring`, `state_score_snapshot`; `engine.state_api`
inside the engine), re-pin the importer set to empty, then delete the module
and the baseline. Prerequisite: `state_umbrella_lint` must cover the test
tree first -- its `EXCLUDE_DIRS` currently contains `tests` -- otherwise the
migration cannot be verified and can regrow unnoticed. Removal is a product
decision (a breaking-change window), not an internal cleanup; no removal date
is set.

**D-09 -- combined pre-v4 rename maps can collapse plan refs (open,
deferred).** Owner: state migration. Where:
`amussis/engine/_state/rename_map.py` (`v4_rename_for` combines the target's
map with each sibling's through `combined.setdefault(old_id, new_id)`)
feeding `amussis/engine/_plan/schema/ref_rewrite.py` (`_rewrite_id_map`
re-keys a container with `renamed[new_key] = entry`). Root cause: pre-v4 ids
are document-local positional spellings, and each document's map is computed
independently (`pre_v4_id_rename_map` -> `v3_id_rename_map`), so the same old
id can name different records in the target and in a per-language sibling.
`setdefault` keeps the target's entry and silently drops the sibling's, and
every plan ref spelled with that old id is then attributed to the target's
record. When two old ids from different documents re-key onto one new id,
`_rewrite_id_map` keeps only the last entry. Reproduced with a v3 target and
a v3 `state-python.json` sibling sharing one id: the target mapped it to
`...#2`, the sibling to `...`, and the combined callable returned `...#2`; a
plan `issue_dispositions` map holding both old ids kept one entry after the
rewrite. Scope: mixed legacy layouts only -- the gate is a pre-v4 target or
sibling, so an all-v4+ set never reaches the combination. Fix sketch:
compute the per-document maps against one shared `taken` set in absorption
order (target first, then `sibling_state_files` order) so colliding sibling
entries are disambiguated instead of overwriting the target's, and the
combined map is injective; if a plan ref cannot be attributed to a document,
keep a colliding old id as an explicit skip (leave the ref unchanged) instead
of guessing. A fix needs a test proving both entries survive; until then this
is a documented deferral.

The scoring-channel decisions from the same review are recorded in
`docs/scoring.md`: D-05 (verified coincides with strict today; both fields
retained) under "Lenient, strict, verified, and objective scoring", and D-06
(sample dampening cancels under pool renormalization) under "Sample
dampening". Status: documented, no code change; owner: scoring. Collapsing
the verified channel or adding a prior to dampening would change persisted
scores, so either is a product decision, not a drive-by fix.
