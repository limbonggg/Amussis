# Amussis Pre-1.0 / 0.1.2 Stability Contract (Preview)

This document defines the stability contract preview for the pre-1.0 release line (currently `0.1.2` in `pyproject.toml`), establishing the public surfaces that are intended to carry [Semantic Versioning 2.0.0](https://semver.org/) guarantees into `1.0`:

- **Pre-1.0 (`0.x.y`)**: Public contracts below are stabilized as the `0.1.2` preview baseline; breaking changes before `1.0.0` are called out explicitly in `CHANGELOG.md`.
- **Patch (`1.0.x`)**: Bug fixes, detector precision improvements, and internal refactors with no breaking changes to public contracts.
- **Minor (`1.x.0`)**: Backward-compatible additions (new CLI subcommands/flags, additive JSON keys, new SDK helpers, new built-in detectors or language adapters).
- **Major (`2.0.0`)**: Breaking changes to any public contract documented below.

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

**Compatibility guarantees**:
- Existing top-level keys and value types in these envelopes will not be removed or renamed without a deprecation notice and changelog entry.
- New keys may be added in minor releases; consumers should ignore unknown fields.
- Non-JSON diagnostic banners or progress text are never mixed into stdout when `--json` is enabled; errors emit the standard JSON `{"error": {...}}` envelope on stdout while keeping human diagnostics on stderr.

## 3. Typed Boundary Contracts (`amussis.engine.contracts`)

`amussis.engine.contracts.StateSnapshotView` (along with its immutable record types `WorkItemRecord`, `DimensionScoreRecord`, and `ScanCoverageRecord`) is the stable, read-only Python boundary for inspecting persisted Amussis state snapshots:

- Construct via `StateSnapshotView.from_state(state_mapping)`.
- Exposed fields and helper methods (`open_items()`, `items_by_detector()`, `coverage_warnings()`) remain backward-compatible across the contract line.
- Malformed or partial raw state dictionaries are coerced deterministically without raising unhandled attribute or type errors.

## 4. SQLite Companion `state.db` Schema & Lossless JSON Migration

When the opt-in SQLite WAL-mode state backend is enabled for a `.json` state file, the database is a companion file beside it (`foo.json -> foo.db`; the default `.amussis/state.json` uses `.amussis/state.db`):

- A database is treated as active only when it is proven to be owned by Amussis; foreign SQLite files are never modified, and unreadable/corrupt owned databases fail closed instead of falling back to JSON or quarantining during read-only inspection.
- Schema revisions are tracked via SQLite `PRAGMA user_version` (starting at `SCHEMA_VERSION = 1`); incompatible future schema versions fail closed with a blocked exit rather than migrating or corrupting state.
- Read-only loads and `state stats`/`state verify` inspect owned databases without creating sidecars or requiring a writable directory.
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

## 6. Deprecation Policy

Once `1.0.0` is released, any public CLI flag, JSON key, or SDK symbol scheduled for removal in `2.0.0` will be marked deprecated for at least one minor release with documented migration guidance before removal.
