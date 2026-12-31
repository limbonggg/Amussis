# Amussis 0.1.x Stability Preview

This document describes the current `0.1.2` preview surfaces. It is not a promise
of backward compatibility: the repository's governing rule remains **no
compatibility promise** (see `AGENTS.md` and
`docs/development/DEVELOPMENT_PHILOSOPHY.md`). The surfaces below describe what
is currently intended to be usable by callers; pre-1.0 changes can still happen
and are called out in `CHANGELOG.md` when they affect users.

Modules under private namespaces (for example `amussis.engine._*` and `amussis.languages._framework`) are internal implementation details and may change without notice.

## 1. Public CLI Exit Codes

All CLI commands adhere to the taxonomy defined in `amussis/base/exception_sets.py`, plus the shell-convention signal exits (`130` SIGINT, `141` broken pipe, `143` SIGTERM):

| Exit Code | Constant | Meaning |
| --- | --- | --- |
| `0` | `EXIT_OK` | Success — command completed and any requested quality gate or check passed. |
| `1` | `EXIT_FAILURE` | Failure — command ran and failed (including a policy/quality gate or verification check failure, or a runtime error the caller cannot fix by changing the invocation). |
| `2` | `EXIT_USAGE` | Usage error — invalid arguments, malformed input, missing required file/input, or rejected attestation/policy; fix the invocation or input and retry. |
| `3` | `EXIT_BLOCKED` | Blocked — well-formed invocation refused by a workflow gate, missing scan (`ScanRequiredError`), lock timeout, forward-incompatible write guard, or untrusted state/plugin environment. |
| `130` | `EXIT_INTERRUPTED` | Interrupted — process terminated by `SIGINT` (`128 + 2`, standard shell convention). |
| `141` | `BROKEN_PIPE_EXIT` (`amussis/base/output/pipe_guard.py`) | Broken pipe — stdout closed early, or stderr is a dead pipe on a normal return (`128 + 13`, standard shell convention); an in-flight non-zero exit (such as `2` usage or `3` gate) is preserved. |
| `143` | (shell convention) | Terminated by `SIGTERM` during a bounded child run (`128 + 15`). |

Automation and CI pipelines may branch on these codes: `2` signals a fixable invocation/input error, whereas `3` signals a workflow or environment gate that must be cleared before retrying.

## 2. Stable `--json` Output Envelopes

The following machine-readable CLI commands emit valid, single-object JSON envelopes on stdout when `--json` (or `--format json`) is passed:

- `amussis plan queue --json`
- `amussis show --json`
- `amussis langs --json`
- `amussis gate --json`
- `amussis trend --json`
- `amussis state stats --json`

**Current contract**:
- Existing top-level keys and value types in these envelopes are documented as the current shape; consumers should still tolerate additive changes and unknown fields.
- Non-JSON diagnostic banners or progress text are never mixed into stdout when `--json` is enabled; errors emit the standard JSON `{"error": {...}}` envelope on stdout while keeping human diagnostics on stderr.

## 3. Typed Boundary Contracts (`amussis.engine.contracts`)

`amussis.engine.contracts.StateSnapshotView` (along with its immutable record types `WorkItemRecord`, `DimensionScoreRecord`, and `ScanCoverageRecord`) is the read-only Python boundary for inspecting persisted Amussis state snapshots:

- Construct via `StateSnapshotView.from_state(state_mapping)`.
- Exposed fields and helper methods (`open_items()`, `items_by_detector()`, `coverage_warnings()`) are the current preview surface; pre-1.0 changes can still happen without a compatibility guarantee.
- Malformed or partial raw state dictionaries are coerced deterministically without raising unhandled attribute or type errors.

## 4. SQLite Companion `state.db` Schema & Lossless JSON Migration

When the opt-in SQLite WAL-mode state backend is enabled for a `.json` state file, the database is a companion file beside it (`foo.json -> foo.db`; the default `.amussis/state.json` uses `.amussis/state.db`):

- A database is treated as active only when it is proven to be owned by Amussis **by its content, not its directory**: the SQLite header must carry Amussis's `application_id`. A non-SQLite file, another application's database, or a pre-existing uninitialized database (`application_id = 0`) at `.amussis/state.db` is never claimed, rewritten, or quarantined; writes fail closed with a typed ownership error and auto-detection treats the store as JSON so commands agree. Unreadable/corrupt owned databases fail closed on read instead of falling back to JSON or quarantining during read-only inspection; the write door quarantines a provably owned corrupt database and retries. A zero-byte file at the state slot (an interrupted save) is the only empty slot a write may initialize.
- Schema revisions are tracked via SQLite `PRAGMA user_version` (starting at `SCHEMA_VERSION = 1`); incompatible future schema versions fail closed with a blocked exit rather than migrating or corrupting state.
- Read-only loads and `state stats`/`state verify` inspect owned databases without creating sidecars or requiring a writable directory: a quiescent database (no `-wal`/`-shm`/`-journal`) is opened immutably, while a database with sidecars joins SQLite's ordinary WAL read path so committed frames are seen.
- `state migrate --to json` writes the JSON file and preserves `state.db` on disk, which remains authoritative while it exists. `AMUSSIS_STATE_BACKEND=json` only forces writes to the JSON mirror; it does not deactivate `state.db`, and JSON-only writes are lost when SQLite is read again. Remove or rename `state.db` after confirming the JSON file holds the state you want.
- **Lossless JSON guarantee**: Full payloads (`state_meta`, `work_items`, `scan_history`, `dimension_scores`) are preserved verbatim alongside indexed columns so round-tripping between JSON state files and the companion database is lossless (including SHA-256 parity and reserved-key rejection).

## 5. Public Plugin SDK (`amussis.sdk`)

`amussis.sdk` is a pure Python 3.11+ standard-library leaf module with zero internal Amussis dependencies (`SDK_API_VERSION = "0.1.2"`).

- **Entry-point groups**:
  - Detectors: `amussis.detectors` (`DETECTOR_ENTRYPOINT_GROUP`)
  - Language adapters: `amussis.languages` (`LANGUAGE_ENTRYPOINT_GROUP`)
- **Public types & helpers**: `PluginFinding`, `PluginManifest`, `DetectorPlugin`, `LanguageAdapterPlugin`, `validate_plugin_manifest`, and `discover_entrypoint_plugins`.
- **SDK compatibility**: Plugins declaring `sdk_version` in the `0.1.x` compatibility line are accepted by `validate_plugin_manifest`; incompatible compatibility-line values fail validation. Manifest validation is total: non-string `kind` values and other malformed fields return an error string rather than raising.
- **Discovery error containment**: metadata enumeration, per-distribution entry-point metadata, and sorting failures are contained; malformed metadata yields a fail-closed error descriptor instead of crashing discovery or `plugins list`.
- **Operator-trust fail-closed guarantee**: `discover_entrypoint_plugins()` enumerates installed metadata via `importlib.metadata.entry_points`, but **never** imports or executes any entry point unless its name is explicitly listed in `trusted_names`. Untrusted plugins remain metadata-only (`trusted=False`, `loaded=None`). Duplicate entry-point names across distributions are ambiguous and never trusted or loaded, even when the name is listed.

## 6. Future stability direction

This preview does not establish a SemVer guarantee or a deprecation schedule.
Any future commitment would need an explicit repository policy change.
