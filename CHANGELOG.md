# Changelog

All notable changes to Amussis are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- One-line POSIX installer (`install.sh`) that installs Amussis as a persistent
  `uv` tool, bootstraps a checksum-pinned `uv` when missing without `sudo`, and
  supports `--ref`, `--extras`, `--core`, `--python`, `--offline`,
  `--force`, `--modify-path`, `--uninstall`, and `--dry-run`.
- Unified documentation tree under `docs/`: landing page and indexes for user
  reference (`docs/reference/`), contributor internals
  (`docs/development/`), and CI fixtures under `tools/ci/`; only
  `docs/SKILL.md` and `docs/scoring.md` remain bundled runtime documents.
- Structured GitHub issue forms, a pull request checklist, a Python 3.11 dev
  container, `.editorconfig`, and `.python-version` for consistent development
  environments.
- SKILL metadata now declares `license`, `compatibility`, and trigger-oriented
  usage; the install prerequisite moved to the top of the skill document and
  the bundled skill version advances to `9`.
- The installed package omits `py.typed` and the `Typing :: Typed` classifier
  while the mypy gate covers a curated allowlist; wheels exclude nested
  language test packages.
- The Python layer-violation scan recognises import-linter's
  `importlinter.toml` configuration file (flat config or `[tool.importlinter]`)
  and refuses non-builtin contract types in it before running the tool.

### Changed
- Next.js route handlers that use the Edge runtime now report imports of Node.js
  built-ins, matching the runtime incompatibility.
- `amussis scan` and `amussis status` print detector coverage and stale-review
  share beside the headline score; the strict score is a pass rate over what
  was measured, and the qualifier now says so.
- `score_confidence` now weights reduced coverage by configured detector weight
  (the share of measured-or-declared weight lost) instead of the single worst
  detector, so one unavailable optional tool no longer reports 0%; the scan
  integrity text names the reducing detector and its share, and scan score
  output uses one decimal precision and labels the strict-versus-lenient gap.
- A retrospective review prepare (`--retrospective`, the default) warns that an
  `--attested-external` import refuses a packet carrying prior verdicts and
  prints the packet context (`blind`/`retrospective`) and supported import
  modes; the refusal is now reachable from the blind packet instead of being
  structurally dead, and an empty retrospective payload is not treated as
  contamination.
- Non-mutating `amussis review` modes (`--validate-import`, `--coverage`, and
  the `--dry-run` previews of `--import`/`--merge`) and `amussis status` load
  state, plan, and configuration without repairing, creating, or rewriting
  project files; a state file that would require recovery is refused with a
  recovery hint. `status` still writes its documented `query.json` reporting
  artifact.
- `amussis langs` now reports each plugin's declared integration depth instead
  of promoting shallow/minimal plugins that expose extra surfaces (for example,
  JavaScript reports its declared shallow depth).
- `README.md` surfaces the one-line installer before the demo, updates the
  install guidance and bundled-skill notes, and links to the unified docs tree.
- CodeQL skips Markdown/assets-only pull requests and cancels superseded PR
  runs; CI comments and fixtures reference `tools/ci/`.
- `trend` and `gate` read the already-loaded state once, read-only; a state
  file that needs recovery now refuses `gate` with the recovery hint instead
  of being repaired behind a verdict.
- `amussis gate` warns on stderr when persisted state records a missing or
  different amussis version, or carries no scan history or metadata evidence;
  the warning is advisory and leaves the gate verdict and exit code unchanged.
- `plan commit-log record` rewrites the configured PR description only with
  the explicit `--update-pr` flag, and refuses that rewrite under
  `--untrusted-project` unless the operator grants
  `--allow-tool-execution network`.
- The bundled skill carries the exit-code taxonomy and the machine-output
  entry points, and `skill install` places `scoring.md` beside it, reporting
  that write in its JSON document; README's scan exit-code claim and the
  scoring notes were corrected.
- Detector phases run sequentially by default when the interpreter holds the
  GIL, use up to `min(4, max(1, cpu_count))` workers on free-threaded Python,
  and honor `AMUSSIS_SCAN_WORKERS` overrides (`1` forces sequential
  execution). Review context collection no longer retains parsed ASTs, and
  Python path/barrel resolution is indexed and memoized, cutting scan time and
  peak memory.
- `amussis config show` displays each key's effective value after the same
  coercion consumers apply, sanitizes displayed values, and marks a stored
  value that was discarded or clamped: `(invalid, using default)` when it falls
  back to the schema default and `(invalid, clamped)` when
  `target_strict_score` is clamped into range; an unknown config key is
  reported once instead of being dropped silently. `target_strict_score` is
  validated with the consumers' coercion (floats and decimal strings accepted,
  clamped to 0..100), and the `(default)` tag no longer accompanies an invalid
  value.
- The optional `scorecard` and `full` extras require `Pillow>=13`, which
  excludes the known vulnerabilities in the 12.x line.
- A global `--exclude` and a subcommand `--exclude` combine in argv order
  instead of the subcommand list replacing the earlier occurrence, and the
  operator-suppress help examples quote their glob patterns.
- The blind review packet no longer embeds operator-environment import
  capability (`supported_import_modes`); import modes are computed when the
  prepare summary is printed, so the packet bytes and HMAC stay reproducible
  across shells with or without an anchor key.
- Colour is disabled by `TERM=dumb` and `CLICOLOR=0` in addition to `NO_COLOR`,
  and the engine hook registry loads the language framework lazily so importing
  one detector no longer imports every language plugin.

### Removed

- Retired persisted plan payloads (`completed_clusters`,
  `triage_force_visible`, `force_visible_ids`), the duplicate `issue_kind`
  field and the legacy `resolved` status member; documents carrying them
  still load.
- The unused PyPI publishing workflow and the installer's `--version` PyPI
  install path. Amussis releases are annotated Git tags with GitHub Release
  notes; there is no package-index release.

### Fixed

- Source-text reads preserve universal newline handling across platforms while
  keeping explicit UTF-8 and Python encoding-cookie decoding.
- `plan resolve` preflight refusals (unknown, protected, out-of-order,
  triage/scan-gated, newer-version, or rejected mixed-batch real targets) now
  fail before acquiring the plan lock and leave state, plan, backups,
  quarantines, siblings, config, and progression untouched. A refusal first
  detected during post-lock concurrent revalidation may leave the newly created
  `.lock` sidecar in place; the sidecar is not unlinked so shared lock inodes
  remain correct. Mixed batches validate and commit both halves in one
  state+plan transaction, so a rejected real half cannot leave a synthetic
  completion behind, and recoverable layouts still resolve. A permitted forced
  workflow resolution records its skip in the same transaction that rotates the
  backup: skipping triage logs `workflow_force_skip`, and a forced bypass of an
  otherwise failing scan gate appends a `scan_gate_force_skip` entry carrying
  the operator note and both scan counts. A gate that passes normally, or was
  skipped by hand, logs no override.
- Review import payloads whose provenance names an unresolvable packet path
  receive the normal policy refusal instead of crashing payload validation.
- Primary state and plan reads honor the shared 64 MiB document cap, a diverging
  SQLite/JSON state pair is reported, and an embedded-plan salvage is recorded
  as a repair so the pre-repair document is preserved.
- The shared tree-sitter parse cache is locked, re-storing one entry no longer
  double-counts its bytes, and coverage explanations merge in a canonical order
  across parallel phases.
- The test suite restores the package logger between tests, removing an
  order-dependent failure.
- Emitted command hints across resolve, plan, review, detect, and state-root
  refusals quote interpolated paths, dimension keys, and import filenames
  safely for POSIX shells.
- Document-producing commands (`next`, `show`, `plan`, `export`) refuse to
  overwrite an existing `--output` file instead of silently destroying it.
- Generic external-tool specs use literal argv execution, and diagnostic-shaped
  external-tool output that yields no parsed entries fails closed instead of
  reporting a clean zero.
- The built-in bash shellcheck phase launches a direct interpreter argv that
  discovers shell files in-process and resolves `shellcheck` outside the
  scanned tree, instead of a shell pipeline through `find`/`xargs`.
- The TypeScript unused-export scanner reads the project's `tsconfig.json`
  through a non-mutating wrapper instead of creating and removing temporary
  config files in the scan tree, refuses project references outside the
  scanned root, and never selects a project-local compiler outside it.
- A failed post-scan plan reconciliation restores the previous state backup
  instead of leaving the state partially updated.
- The rest of the repository-controlled documents now honor the same 64 MiB
  cap: project config with its backup and corruption fingerprint, the
  detector cache, retained review packets and legacy state; an oversize
  document is refused loudly instead of parsed as a clean prefix, and is not
  then copied aside by an unbounded quarantine read.
- A state document whose `version` is a non-canonical value (a string, a
  bool) no longer discards the live embedded plan during migration, and a
  readable spelling (`"7"`, `7.0`) is coerced instead of reset to v1.
- Scores abstain instead of publishing a pool-collapse headline when only
  placeholder assessments and zero-check potentials remain.
- `next` no longer alternates between "Queue cleared!" and "Nothing to do!"
  on an idle queue whose score did not move from the frozen plan start.
- The blind review packet no longer rewrites a prohibition into "do NOT read
  this blind packet".
- Scan merging no longer loses work items when a re-keyed finding id collides
  with an already-fixed record, carried scan state merges per sub-key, and a
  plan save loads the real on-disk state instead of overwriting it with a
  stale in-memory copy.
- A rollback after a failed post-scan reconciliation reloads the authoritative
  state store (SQLite or JSON) instead of a stale JSON mirror and restores it
  with the denominators of detectors that could not be measured intact, and
  the absent-language sweep is persisted in one write.
- Security findings keep a stable identity when Bandit reports them at a
  different position, so resolving one no longer reopens a duplicate;
  persisted Bandit ids and plan references are re-keyed at load from the
  stored finding line, while explicit non-Bandit and C++ `check_id` records are
  left untouched.
- TypeScript fixers remove only literal initializers: bare identifiers are
  kept because reading them can invoke a getter or throw, and call initializers
  are rewritten as guarded expression statements instead of deleted.
- `next` no longer gates execution on queued ids that cannot be served, and a
  met strict target reports its open blockers instead of coaching another
  scan. `next` serves stop-gate blockers behind queued mechanical work while
  keeping auto-queue detectors queue-driven: the stop-gate warning still
  counts auto-queued blockers such as tier-4 `satd`, but forced execution
  excludes them; a queued auto-queue item is still served normally.
- A file-finder failure is disclosed in the by-language summary instead of
  being silently dropped, and a failed plan supersede during the
  absent-language sweep aborts that sweep rather than persisting a swept
  state beside an unsuperseded plan. Tree-sitter read losses are charged to
  the detector that caused them.
- `plan resolve` holds quarantined references against step completion,
  non-object issue dispositions are repaired on load, and carried score
  dimensions are disclosed beside the headline.
- Go projects run the coupling phase and god-struct detection again.
- The operator config directory and file are created owner-only (0700/0600),
  and tool-output previews are stripped of terminal control sequences before
  reaching stderr.
- Plan loads read the authoritative SQLite store instead of a stale JSON
  mirror, so a plan verb can no longer overwrite queue order, clusters or
  overrides with stale data; plan load also reconciles Bandit security ids
  exactly like state load, and the reference rewrite covers
  `superseded.candidates`.
- Occurrence suffixes for reconciled security ids are assigned in source
  order, and a v3 re-key keeps the old id when the stored code block was
  truncated instead of minting an id a fresh scan never produces.
- A post-scan restore treats an untrusted state directory as "no checkpoint"
  and returns to the original failure instead of raising a second error.
- A failed final stdout flush now exits nonzero even after a zero exit status
  (help/version), broken pipes exit 141, and the `/dev/null` descriptor used
  to silence a failed stream is closed.
- Python AST cache entries are dropped at every scan-pass boundary, and the
  walk cache evicts its oldest entry instead of refusing new ones at the cap.
- Dict-key clustering matches the exhaustive result for non-positive
  thresholds and no longer degrades to all-pairs for tiny shared-key literal
  sets.
- C# project and support-project discovery stays inside the scan root,
  `project.assets.json` is read bounded and never through a symlink, and
  `.csproj` parsing refuses DTD/entity declarations and oversized files instead
  of hanging or raising an uncaught parser error.
- Perl findings are attributed by physical file and line.
- `--validate-import` applies the same payload, trust-mode, partial-skip,
  corrupt-protection, session-drift, and pending-score refusals as `--import`,
  and a plan-only document written under the lock is treated as persisted
  content; the prepare capability label no longer advertises
  `--attested-external` without an anchor key; `query.json` and
  provenance-named packet reads are size-bounded, retained review-packet reads
  share a 16 MiB cap, and deeply nested packet JSON parses without crashing.
- `amussis tree` and `amussis viz` name the root from the scan target (or the
  project directory for `.`) instead of a hardcoded `src`, strip a real
  scan-target prefix so `tree --path pkg` does not render `pkg/pkg/`, and
  resolve `--focus` scan-relative with a project-relative fallback; tree output
  sanitizes repository-controlled filenames and issue summaries before printing
  them.
- Language auto-detection no longer selects TypeScript from `tsconfig.json`
  alone when the project has no TypeScript sources: a source-bearing language
  wins, and a config-only tree falls back to the marker language only when
  that marker can exist without sources.
- TypeScript fixers preserve token boundaries around comments, keep a
  declaration followed by a multi-line comment, detect tagged templates from
  the AST, and emit a leading semicolon when rewriting a declaration to a
  statement.
- Dart coverage import and barrel resolution anchor relative paths at the
  project root instead of the process working directory, and Dart extraction
  recognizes functions declared on the same line as `@override` or nested and
  generic annotations.
- Tree-sitter detectors report reduced unused-import coverage for grammars
  whose imports cannot be decided from syntax (Dart) instead of a clean zero,
  and resolver caches reset at scan boundaries.
- A truncated external-tool report names the tool, the byte cap it exceeded,
  and an achievable remedy (narrow the scan scope or exclude generated files)
  instead of an internal setting no user can raise; truncated shellcheck output
  fails closed instead of parsing as a complete report.
- The score nudge after a command no longer prints a green "target reached"
  while a tier-4 or security blocker is open; the reveal and the blocker
  branch keep the reduced-confidence dim treatment, and a blocker line is no
  longer dropped when another warning is printed beside it.
- Score confidence counts only real detectors at their configured weight (the
  synthetic subjective assessment is no longer a full-weight entry), never
  reports `reduced` at 100% when only zero-weight detectors were reduced, and
  coerces a boolean confidence to its documented 0.0/1.0 meaning.
- SQLite-only checkouts no longer recurse infinitely or let a stray
  legacy-looking `state.json` shadow the database, so plan loads and saves
  stay on the active store.
- Trend history treats an identical timestamp as the already-recorded scan, so
  a between-scan edit (including after the 20-row history cap) no longer
  appends a duplicate point; when timestamps are missing, the scan number is
  the fallback. A security-id occurrence suffix invented by collision dosing
  no longer prevents healing a stale plan reference to the original legacy id.
- Batch-shim refusal is limited to real `cmd.exe` hazards: arguments
  containing whitespace, grouping parentheses (`( )`), or batch-parameter
  delimiters (`; , =`) are double-quoted, so quoted `& | < > ^` and
  parentheses (for example a Windows user path with `&` or `pkg(1)`) are
  supported; unquoted `& | < > ^` operators, and `% ! "` or control
  characters in any position, are refused, and `UnsafeToolInvocationError` is
  reported as a tool failure at every spawn seam (Knip, unused exports,
  generic fixers, CXX tool argv, Roslyn, git probes, review baseline,
  scorecard metadata, Cargo metadata, shell discovery) instead of escaping the
  command. The Roslyn timeout message quotes the effective scan-deadline
  timeout.
- C# `.csproj` fallback parsing rejects UTF-16/UTF-32 XML with NUL bytes, and
  the missing `defusedxml` warning fires only when a parse actually falls
  back instead of at plugin import.
- TypeScript fixers refuse a declaration sharing its line with another
  statement and skip braceless control bodies, so rewriting or deleting can no
  longer drop a live binding or run an initializer unconditionally.
- `amussis detect <lang> <tool-id>` sanitises entry file/message/summary
  fields as well as the summary message.
- Language auto-detection's unique-marker bonus applies only to `tsconfig.json`,
  and the cold static shortcut bails out when a source-dependent marker is
  present, so cold and warm answers agree.
- `review --prepare` survives a pathologically nested `query.json` and a
  symlink loop in packet pruning; `plan resolve` expands patterns and clusters
  against the locked plan so protection and target sets agree, and a completed
  `workflow::run-scan` row left in `queue_order` resolves instead of refusing
  forever. An active `workflow::run-scan` row is refused with exit `3` and an
  `amussis scan` remedy instead of being marked complete without scanning,
  while metadata-only cleanup paths still re-serve the scan.
- `amussis plan queue` rows carry their stable item ID so they can be joined to
  resolve commands; `plan apply` names `plan promote <id> top` as the remedy
  for ids shown by `plan queue` but not yet in the plan, and queue/triage
  commands match their documentation: `--include-skipped` lists deferred and
  triaged-out items, a rejected strategize report is validated before triage
  starts or the plan is rewritten, and `plan resolve --attest` works as the
  documented alternative to `--note`.
- The `amussis resolve` front-of-queue shortcut no longer lets a front
  auto-cluster jump a visible, plan-backed workflow row (the resolve refuses
  with exit `3`); unplanned, stale, and unserved entries stay exempt.
- Scan language disclosure walks the tree once and reports a finder failure
  through the existing warning instead of aborting the scan.
- Operator-config saves strip group and other permission bits from pre-fix
  files (keeping owner bits and tightening an identical-content save too),
  close the raw descriptor when `fdopen` fails, and `PathMemo(0)` and a removed
  working directory no longer crash path resolution. The triage strategize
  hint uses an inline `--report` placeholder instead of naming a file the user
  was never told to create.
- A broken stdout/stderr descriptor that `os.open(/dev/null)` reuses no longer
  leaves the stream on a closed fd, and an in-flight non-zero exit code is
  preserved when stderr had already hit a broken pipe; the gate warning caps a
  checkout-supplied `tool_version` before echoing it.

## [0.1.2] - Unreleased

The 0.1.2 release line, prepared but not published: no `v0.1.2` tag or GitHub
Release exists, and publishing is owner-triggered
(`docs/development/release/PUBLISHING.md`). The entries below describe what the
tagged release will contain.

First public release: a codebase health scanner that scores mechanical and
subjective quality, then works through a persistent, prioritized fix queue.

### Added

- `amussis gate` policy-as-code quality gate (`--min-strict`, `--min-objective`,
  `--max-t1`, `--max-open`, `--max-coverage-warnings`, `--policy FILE`,
  `--json`) backed by typed `StateSnapshotView` contracts.
- `amussis trend` historical score velocity and regression analytics
  (`--window N`, `--json`) over `scan_history` and current state snapshots.
- `amussis state {migrate,stats,verify}` first-class SQLite WAL companion
  database (`foo.json -> foo.db`; default `.amussis/state.db`) migration and
  integrity verification, with automatic companion-database detection on
  load/save when owned by Amussis and no environment variables required.
- Public plugin SDK (`amussis.sdk`, `SDK_API_VERSION = "0.1.2"`) with
  fail-closed `importlib.metadata.entry_points` discovery (`amussis.detectors`,
  `amussis.languages`) and the current stability preview (`docs/reference/stability.md`).
- Runtime opt-in direct-mode guardrail bypass (`AMUSSIS_WORKFLOW_MODE=direct`)
  skipping optional triage-stage ceremony gates in `guardrails.py`.
- Opt-in ACID SQLite WAL state backend (`AMUSSIS_STATE_BACKEND=sqlite`,
  storing normalized indexed `work_items`, `scan_history`, and
  `dimension_scores` tables in a per-state companion database (`foo.json ->
  foo.db`; default `.amussis/state.db`) with lossless JSON↔SQLite migration)
  plus compact JSON serialization (`AMUSSIS_COMPACT_STATE=1`).
- Frozen typed state boundary contracts (`StateSnapshotView`, `WorkItemRecord`,
  `DimensionScoreRecord`, `ScanCoverageRecord` under
  `amussis.engine.contracts`) for strongly-typed read-only state projections.
- Workflow-mode resolver (`workflow_mode.py`, `AMUSSIS_WORKFLOW_MODE=direct|triage`):
  triage guardrails remain the default; `direct` is explicit opt-in and
  `triage` explicitly keeps guardrails active, alongside the documented
  deprecation and extraction roadmap in `docs/development/ARCHITECTURE.md`.
- `amussis scan --changed-since REF` adds an incremental result-update scan
  mode: it analyzes the full project corpus using committed and working-tree
  changes since a Git ref, then upserts findings for changed files and resolves
  findings for deleted or renamed-away files. Full-project denominators and
  unchanged findings are preserved when a prior full scan exists; first-run
  scoped scans are marked partial, and external linters still run project-wide.
- `amussis scan --coverage-report FILE` ingests optional LCOV (`lcov.info`) and
  Cobertura XML (`coverage.xml`) coverage reports (with XXE and size hardening)
  into the test-coverage detector alongside structural test-gap analysis.
- Turnkey composite GitHub Action (`action.yml`, pinned to a release commit
  SHA, e.g. `limbonggg/Amussis@<commit-sha>`) sets up Python, installs Amussis,
  runs `amussis scan`, publishes a job summary, exports SARIF 2.1.0 findings,
  and optionally gates on `min-strict-score`.
- `amussis review --init-key` generates an operator-scoped review anchor key
  file outside the scanned repository (`0600` permissions) for blind-packet
  HMAC signing, removing the need to manually craft and export
  `AMUSSIS_REVIEW_ANCHOR_KEY` in every shell.
- `amussis review --trust-dimensions <path>` and `--untrust-dimensions <path>`
  pin and revoke SHA-256 digests for project-local custom review dimension
  overlays (`.amussis/dimensions.json`) in operator-scoped
  `trusted_dimension_overlays` config (fail-closed until explicitly pinned).
- `amussis langs` now reports each language plugin's explicit integration tier
  (`deep`, `standard`, or `adapter`) and supports `--json` machine-readable
  output.
- `amussis plan queue --json` / `--format json` emits one JSON queue document
  on stdout (zero-match included) with triage prose on stderr; `--output FILE`
  stays file-only and JSON refusals carry the standard error envelope.
- `amussis show --json` / `--format json` writes the existing show JSON
  document to stdout as one document on both match and zero-match paths;
  `--output FILE` remains file-only, and payloadless views refuse with one
  JSON error document.
- `status --json` and `status --by-language --json` now expose top-level
  `partial_scope` and `scope_qualification`; the terminal by-language view
  prints the same qualifier on the aggregate and per-row lines. A clean
  detector that abstains from an incomplete dimension marks that dimension
  partial, and a carried-forward partial dimension keeps qualifying the
  headline.
- `scan --profile {objective,full,ci}` makes the queue shape explicit.
  The default invocation (omitting the flag) is `objective`: mechanical
  findings are executable without synthesized subjective-review/workflow/triage
  placeholders, while
  preserving the full mechanical detector set subject to `--skip-slow`.
  `full` retains placeholders; `ci` disables slow phases and bypasses the
  scan queue gate. `review --prepare` remains independently available.
- `status --json` now exposes `score_evidence`: the complete measured checks
  and verified detector coverage, including per-language/incomplete-detector
  provenance. A partial or unconfirmed result remains scoped evidence; it
  cannot silently replace a confirmed complete denominator.
- `--untrusted-project` plus repeatable
  `--allow-tool-execution {reads_project_config,executes_project_tool,executes_project_build,network,cli}`
  provide per-invocation, operator-only consent for external tool execution.
  Invalid or missing declarations fail closed; scoped child review scans
  preserve the parent's existing consent without consulting scanned-project
  configuration.
- Production subprocesses, including Git metadata probes, share bounded
  execution with per-stream output caps, explicit truncation flags, timeout
  process-tree termination and a shared scan deadline configurable via
  `AMUSSIS_SCAN_TIMEOUT_SECONDS`. Truncated/time-limited results are tool
  failures, not clean zero findings. Operational deadlines do not sandbox
  explicitly permitted arbitrary project code.
- `amussis plan apply PAYLOAD_FILE` bulk-organizes the plan from one JSON
  payload (`cluster` / `defer` / `queue` actions, `schema_version` 1):
  the payload is validated whole before anything is written, then
  materialized in a single state+plan transaction (state and plan save
  together or neither does). `amussis plan apply payload.json --dry-run`
  previews the result without persisting, and
  `amussis plan schema [--output FILE]` prints the payload contract so
  producers build from the emitted shape. A malformed payload exits `2`
  naming every violation; a well-formed payload refused by a gate
  (synthetic id, protected review item) exits `3`. Applying completes
  nothing — resolution authority stays with `plan resolve` /
  `plan skip --permanent` / `plan reopen`.
- `amussis skill install` copies the bundled skill document into the
  detected harness skills directory (`.agents/skills`, `.claude/skills`,
  `.omp/skills`, or `.codex/skills`, in that order; `--path DIR` overrides),
  refusing to overwrite a foreign file or a newer stamped version without
  `--force`. `amussis skill path` prints the bundled document's package
  path and version so a harness can load it directly. Both accept `--json`.
- `amussis export --format sarif` writes open findings as a SARIF 2.1.0
  document for code-scanning integrations. Each result carries the detector
  as its rule id, the issue tier mapped to a SARIF level, and the recorded
  line when one exists; suppressed and resolved findings are omitted.
- The `satd` detector counts TODO/FIXME/HACK/XXX markers in comment
  contexts per file, scored through the Code quality dimension — the
  self-admitted-debt channel the mechanical pool was missing.
- Work-queue ranking now weights file-scoped items by behavioral hotness:
  files that churn often in git history and carry several open issues rank
  ahead of equally impactful cold files (bounded 1.5x boost on the internal
  impact estimate; scores are unchanged). The churn read degrades to a
  neutral multiplier when git is unavailable. `amussis next` explains the
  boost wherever it reorders output (item cards, compact and grouped
  views, cluster samples, markdown and JSON).
- Review evidence protects each dimension's own open findings: a file
  carrying an open work item whose detector maps to the dimension is
  promoted ahead of the per-dimension quota cut (rank order preserved,
  the collector pool boundary untouched, truncation disclosure stays
  truthful). Previously a dimension's flagged files could fall below the
  cut when other rubric signals ranked higher.
- The `contract_coherence` evidence ranker now leads with its own rubric
  signals (error-contract hotspots, typed-dict promise violations,
  API-surface ownership) instead of half-blending `abstraction_fitness`,
  which on large corpora produced identical evidence for both dimensions
  (measured Jaccard 1.000 before, 0.667 after on a Django-sized pool).
- Cross-dimension duplicate detection now normalizes summaries (stopword
  removal, naive stemming) and compares token-set Jaccard against a
  sequence-similarity arm, improving paraphrase recall; the warn-only,
  same-file, cross-dimension contract is unchanged.

### Fixed
- **Bounded child-process pipes are always closed in `finally:`.**
  `amussis.base.process_runner.run_bounded` now closes `stdout`, `stderr`, and
  `stdin` pipes after drain/writer threads join on both normal and error paths,
  eliminating `ResourceWarning: unclosed file` file-descriptor leaks.
- **Detector double-counting eliminated for `satd`/`todo_fixme` and
  `empty_except`/`silent_except`.** Python and TypeScript smell detectors no
  longer duplicate markers already owned by the dedicated `satd` detector or
  double-count empty exception handlers as silent-except smells.
- **Missing-tool Bandit coverage warnings are deduplicated and `scan`/`next`
  queue counts align.** When Bandit is unavailable, reduced coverage is
  reported once instead of duplicated across adapters, and the scan summary's
  queue count matches `amussis next`.
- **A failed plan-reconcile save no longer leaks into the scan's final state
  write.** The scan restores the last successfully persisted state in place
  before its enclosing transaction flushes, so the failed reconcile mutation
  is neither hidden nor persisted as split state; progression stays
  suppressed and the next scan converges.
- **Operator config changes invalidate detector caches.** Security results
  now track `bandit_skip_tests` and boilerplate results track
  `allow_jscpd_npx` in their fingerprints, so changing either operator
  setting recomputes unchanged files instead of replaying stale findings.
- **`--state` works after every `plan` action.** The trailing spelling now
  parses identically to the leading `plan --state FILE action` form across
  all direct and nested plan subcommands, using one SUPPRESS-default flag
  copy per action.
- **Detector-cache corruption self-heals for boilerplate and security
  results.** A matching fingerprint with malformed cached entries now reads
  as a whole-slot cache miss and recomputes instead of crashing every later
  scan on a missing subscript.
- **Temporary skip stamps use the folded lifecycle count.** `plan skip`
  and `plan apply` deferrals now stamp `skipped_at_scan` from the folded
  lifecycle count, so deferred mid-queue scans no longer extend a
  temporary skip's resurface wait beyond its boundary-scan threshold.
- **JSON refusals answer with one error document.** `detect --json`,
  `backlog --format json`, `status --json`, `next --format json`,
  `show --json`, `review --format json`, `plan resolve --json`, `skill --json`,
  and `dev workflow --json` now emit the standard error envelope for refusals
  that previously left stdout empty, including pre-dispatch and dispatcher
  refusals; self-emitting paths mark the exception so exactly one document
  reaches stdout. `skill install --force` replaces an unreadable target.
- **Deferred scans are marked in progression events.** `scan_complete`
  payloads now carry `deferred: true` for mid-queue scans, so audit readers
  can distinguish them from boundary scans without inferring from empty
  attribution fields.
- **`plan apply` payloads are bounded and the contract is explicit.**
  Payload files are capped at 1 MiB, actions at 1000, ids per action at
  1000, and total targeted ids at 10000; `plan schema` publishes the
  limits, known-id universe, refusal catalog, and dry-run loader behavior.
  `schema_version` now rejects non-integer values such as `1.0`.
- **Compiler-as-linter adapter plugins are structural-only.** Scala, Zig,
  Nim, OCaml, and F# no longer run compiler/build commands that could
  report a clean scan on a no-op; they use tree-sitter structural analysis
  and report linting as missing, joining Julia.
- **Partial-scope qualification reaches every display surface.** A mixed state
  with a complete dirty detector alongside clean incomplete detectors now
  carries the top-level qualifier, aligns per-language rows with their
  recomputed slice, and shows the qualifier in status, plan, scorecard, scan
  summaries, and communicate-score baselines. The terminal status line also
  names dimensions that fully abstained alongside partially measured rows.
  The integrity banner renders the stored scoring reason and prints both the
  kept and synthesized denominator advice when a mixed reason names both.
- **Sibling-owned plan members survive reconciliation.** The absence fallback
  requires an id to be absent from the known-id union; both the post-scan and
  absent-language sweeps capture pre-normalization sibling memberships from
  the plan load that actually resolved (repaired primary or backup) and
  restore them for manual clusters (falling back to the tombstone's origin
  cluster) without fighting auto-cluster protection, and persisted subjective
  requests keep stored queue metadata while unscored requests no longer carry
  a default 100 score.
- **Twin occurrence pairing keeps dispositions on the surviving finding.**
  When a shrinking occurrence group mixes open and disposition-carrying twins,
  the disposition record takes the surviving slot, evicted open records park on
  vacated slots, and equal-count rescans keep index order.
- **Child-process execution cleanup is bounded and non-masking.** POSIX
  main-thread calls route SIGTERM through the same tree cleanup and exit
  `128 + signal`; cleanup failures never replace the original interrupt.
  Spawn guard coverage includes `getoutput`/`getstatusoutput`,
  nested collection/conditional callables, star imports, and unparseable
  files (fail closed). Read-only Git probes neutralize ambient config and
  placement keys and disable promisor lazy fetch where supported; sibling
  state reads are bounded at 64 MiB and warn by filename when unreadable,
  oversize, or truncated.
- **Python unused-detector and jscpd report boundaries are explicit.**
  Missing-linter and consent-refusal coverage both use the
  `tool_execution_refused` reason, distinguished by their remediation text in
  the trust reference; jscpd report paths must be regular files and share the
  runner's 16 MiB read cap.
- **Malformed dimension rows no longer crash reporting.** `compute_health_breakdown`
  skips non-dict dimension entries and the unscored callout treats an
  `AttributeError` as neutral, so a malformed `dimension_scores` payload
  cannot fail scan or status output after the scan succeeded.
- **Incomplete-only score snapshots abstain from the headline.**
  `measured_score_snapshot` returns unavailable whenever every readable
  potential is incomplete, even when dimension rows exist; raw stored
  numbers and the dimension drill-down remain available. A dirty
  narrowed-first scan therefore no longer publishes a pool-collapse score
  as a project measurement.
- **Partial-scope reasons and disclosure match the measurement.** Scoring
  integrity distinguishes a missing denominator from incomplete migrated,
  scoped, legacy, or complete-plus-incomplete denominators; clean abstained
  detectors mark their policy dimension partial; carried-forward partial rows
  still qualify the aggregate, and by-language JSON falls back to a partial
  row's qualification when no aggregate exists. The score guide now reads
  verified = strict today (unverified resolutions stay charged).
- **Queue boundaries include readable sibling state files.** Readable
  `state-*.json` siblings contribute their issue ids to queue-boundary and
  reconciliation decisions, while unreadable or malformed siblings fail
  closed. The mid-cycle display gate uses the shared queue-boundary predicate
  with the state path, persisted open assessment requests remain queued even
  when no dimension is currently wanted, and the postflight display phase
  agrees with the snapshot.
- **Interrupts terminate the child process tree.** `run_bounded` now
  terminates the process tree on `KeyboardInterrupt`/`BaseException` during
  wait, communicate, or drain, joins drain/writer threads, and re-raises;
  never-started threads are skipped during joins. POSIX coverage uses a real
  child and grandchild; Windows uses deterministic fake-process tests and
  documents the platform limit.
- **Large tool outputs stay bounded and loud on overflow.** `git ls-files`
  gitignore listings, bandit JSON, and knip JSON use a raised 16 MiB
  per-stream cap; jscpd report files are read bounded at 16 MiB. Over-cap
  output still degrades loudly (reduced coverage, warning, or unmeasured)
  and is never parsed as clean complete output.
- **Direct spawns outside the bounded runner are rejected by the test guard.**
  The spawn allowlist covers aliases, `getattr` call sites, and ternary/tuple
  bindings; the child-env scrub guard closes the same conditional/alias
  shapes. `gh` metadata probes receive the read-only git-config environment
  overlay, and the operator repository-root probe uses the read-only git
  argv.
- **Python unused-tool refusals use one machine reason.** The refusal reason
  token is now `tool_execution_refused` (previously `detector_unavailable`),
  matching the tool-execution policy vocabulary.
- **Autofix checkpoint guidance no longer advises pushing.** Dry-run and
  pre-fix reminders tell the operator to commit or stash a checkpoint
  themselves instead of printing a `git add -A && git commit && git push`
  recipe.
- **Tree-sitter is bounded below 0.28.** The optional dependency range is now
  `tree-sitter>=0.25,<0.28`, avoiding an unverified future major-line update
  in the extras.
- **Tool execution preserves portable text and argument semantics.** Bounded
  stdout/stderr decoding restores universal newlines, including CRLF and lone
  CR from child tools. Verified invocations of the running Python interpreter
  keep quoted shell-metacharacter data as literal `-c` arguments instead of
  routing through `cmd.exe`; Windows tokenization preserves paths and
  single-quoted payloads, while unquoted shell operators keep shell routing.
- **Tool-consent refusals keep the operator's exact remedy.** Ruff, pyflakes,
  jscpd and Bandit preserve reduced coverage with the verbatim
  `--allow-tool-execution ...` policy message instead of generic installation
  advice; refusal occurs before a probe or spawn and is not cached as complete.
- **Mechanical dimensions no longer pool different denominator units.**
  Each detector produces a bounded weighted pass-rate from its potential and
  failures; the dimension is the global mean of those rates. A zero-potential
  detector contributes no pseudo-measurement instead of being diluted by
  unrelated file or function counts. Partial detector runs are recorded as
  incomplete rather than used to select a favorable confirmed denominator.
- **Self-reported fixed/false-positive resolutions stay charged until
  corroborated.** Strict and verified both preserve that charge until the
  reconciler establishes coverage and resolution evidence; a free-text
  operator verdict alone does not remove the finding's cost. `plan resolve
  --verdict fixed|false_positive --verdict-reason strict-is-corroborated`
  supports the explicit typed form; `--verdict-reason` is required with
  `--verdict`, normalizes snake-case spellings, and never fabricates scan
  evidence. Bulk `plan apply` rejects completing verdict fields.
- **The follow-up review scan can no longer execute a repo-planted package.**
  The post-import scan re-enters `python -m amussis` with the project root as
  its working directory; without `-P` that directory lands on `sys.path`, so a
  top-level `amussis/` package planted in the scanned repo would shadow the
  real one. The child now launches with `-P` (editable installs still resolve
  via site-packages), with a planted-package regression.
- **Scans no longer rewrite Julia source.** The Julia generic plugin ran
  `JuliaFormatter.format(".")`, which formats in place, during a read-only
  scan. It is now tool-less and honestly reports missing lint coverage; the
  generic plugin contract accepts a language that declares no safe detector.
- **`progression.jsonl` is created owner-only.** The append path used the
  default `0o777` open mode (`0o755` under umask); new files are now `0o600`,
  matching the lock files.
- **`amussis viz` renders fully offline.** The treemap no longer loads D3 from
  a CDN (unpinned, blank offline); a self-contained inline renderer needs no
  network and executes no remote script.
- **Consolidation no longer discards dispositions on collision.** When
  consolidating per-language state files into `state.json`, byte-equal
  duplicate records merge silently (a crash-retry re-merge no longer counts
  phantom collisions), while a *differing* record under the same id blocks
  that source file's rotation instead of being silently dropped: the ids
  are named, the sibling stays on disk, and nothing is consumed. The
  paired-plan reference rewrite now fires whenever a sibling migration
  actually re-keyed ids (any pre-v4 sibling), not only when the target file
  itself declared v3 — the mainstream per-language upgrade path no longer
  orphans `queue_order` / skip notes / cluster memberships.
- **A failed language finder no longer reads as absence.** The `lang_absent`
  sweep is skipped for a language whose presence finder errored (a tree it
  could not walk is not proof the language is gone); records keep their own
  file evidence — a record whose anchored file exists is never resolved
  `lang_absent` — and suppressed records are never swept.
- **The review anchor key is stripped from child tooling environments
  after caller overrides, under any casing**, and while the key is set the
  amussis process marks itself non-dumpable on Linux at startup
  (`prctl(PR_SET_DUMPABLE, 0)`), closing the same-user
  `/proc/<pid>/environ` readback channel for spawned children.

- **`plan apply` defer now carries the interactive skip contract.**
  Deferring more than five ids in one action requires `confirm: true`
  and a non-empty reason (the interactive bulk-skip threshold; the
  phrase attestation is not required here), a payload that both defers
  and clusters the same id is refused instead of silently undoing
  either disposition, and apply defer flips the state work item to
  `deferred` exactly like the interactive door — an existing entry's
  reason and attestation are preserved unless the payload supplies new
  ones, and `plan unskip` reopens apply-deferred items.

- Advisory lock sidecars (``state-*.json.lock``) are created with
  owner-only 0600 permissions instead of inheriting the process umask
  default (0755 on a typical umask); both the ``O_NOFOLLOW`` fast path and
  the lstat-guarded fallback open with the mode.

- ``amussis --version`` in an uninstalled checkout now reports the package
  version instead of ``(version unknown)``: the version resolves from
  installed metadata, then the package's own ``__version__``, and a drift
  test pins both constants to ``pyproject.toml``.

- The strict-target banner no longer celebrates ``reached!`` while score
  confidence is reduced: the scan score reveal, the post-scan score update,
  and the ``status`` summary all print the dim ``Strict X (target: Y)``
  form instead, so a partial scan cannot advertise a target it has not
  fully measured.

- Open subjective review placeholders are counted and labelled as
  ``assessment request(s)`` (with matching singular/plural verb) on every
  surface — ``next``, ``show``, ``status`` and the scan follow-up — instead
  of mislabelling the open-issue count as a file count, so a two-file
  project with open review work no longer reads as ``N files need review``.

- Strategy hints and the score-shift regression headline now coach the
  queue-first scan policy — finish the queue first, use
  ``amussis scan --measure-only`` for mid-queue proof, and run a full
  ``amussis scan`` after the queue drains — instead of instructing a plain
  rescan after each fix or phase.

- Triage step enrichment now recognizes any in-repo relative path
  (``amussis/…``, ``tools/…``, ``dev/…``, not just ``src/`` and
  ``supabase/`` prefixes) when validating a plan's cited files; HTTP(S)
  URLs are ignored, bare dotted symbols stay invisible, and repo-root
  containment is unchanged.

- Child processes spawned by scanners and fixers (ruff, bandit, jscpd,
  cargo, git, ktlint, …) no longer inherit ``AMUSSIS_REVIEW_ANCHOR_KEY``:
  every production spawn builds its environment through
  ``build_child_env``, which removes the review-trust anchor key
  (exact-name scrub — the hermetic sandbox marker and the
  operator-config override survive into children), enforced by a
  zero-tolerance AST guard over all production subprocess call sites.

- The line-shift re-key bug is closed: deleting an unrelated line above
  an open finding no longer auto-resolves it as absent while reopening it
  as a new record with reset history — the failure mode that silently
  inflated fix counts, falsely completed clusters, and forced a rescan
  gate between every fix.

- Four silent merge losses are closed: a suppressed finding whose
  detector confirmedly stops reporting it stays suppressed instead of
  auto-resolving as verified absence (operator disposition outranks
  tree evidence); a language whose finder finds no sources resolves its
  surviving records with scan-visible evidence (``lang_absent``) instead
  of leaving them open forever with no detector left to run; a manual
  cluster no longer completes at a scan boundary when a member's absence
  lacks scan evidence (repair-dropped or language-zombie records); and
  unmatched autofix fixer symbols are reported instead of silently
  skipped.


- Scorecard fonts no longer collapse to a single fixed-size bitmap font on
  non-Debian Linux hosts: candidate resolution now searches installed font
  directories by basename (Fedora/RHEL vendor dirs, Homebrew, user fonts),
  the sans fallback chain includes Liberation Sans and Noto Sans, and the
  last-resort default honors the requested size. Type scale across the card
  is larger throughout so tables and footnotes stay readable at typical
  display widths.


- An unknown persisted disposition decision now refuses `plan triage
  --confirm organize` with an actionable exit-3 message naming the issue
  and the remedy, instead of passing through a cast.
- Tree-sitter capability reporting probes the real import before claiming
  the extras are absent, and an unanswered probe is treated as unknown
  rather than absent.
- Operator-config containment revalidates its memoised repository root via
  a git fingerprint (including ancestor repositories), so a directory
  repurposed in-process cannot serve a stale answer.
- Read-only Git metadata discovery no longer runs `git status`: its
  `info/attributes` filter path could execute a repository-selected command.
  Working-tree cleanliness is explicitly `None`/not measured, review baselines
  retain HEAD but omit a fictitious status hash, and autofix emits a general
  checkpoint reminder. Branch, root and commit observations remain available.
- A locally installed `jscpd` is version-probed once and warns when its
  major/minor differs from the pinned npx version (the binary used does
  not change).
- TypeScript edge-handler auth detection no longer misses unauthenticated
  handlers or clears unsafe ones by accident: every `serve()`/exported
  handler body is checked (previously only the first), the lookup fallback
  requires the negated/null branch to guard the identifier bound by the
  awaited auth lookup (with the denial inside that branch), all searches
  run on comment/string-masked source with preserved offsets, and SQL
  `security_invoker` clauses bind to the view they name instead of clearing
  any later view in the same window.
- Review score trust is harness-agnostic again: `--attested-external` no
  longer requires a `claude` provenance runner (the allowlist made the
  trust gate harness-specific, against the skill-only integration
  stance). Trust continues to come from the blind-packet HMAC, its
  SHA-256, `blind=true`, and the attestation; the runner field is
  self-reported metadata validated as a plain token, and the prepared
  provenance block now names the generic `external` runner.
- Framework spec getters (`get_framework_spec`, `list_framework_specs`)
  now self-heal the builtin registry like the extensions query already
  did — reading before any extensions lookup no longer returns an empty
  registry.
- Follow-up hardening of the measurement lane: the scan runtime now refuses
  contradictory `--measure-only`/`--force-rescan` combinations for library
  callers too (not only the CLI), and the post-scan reconciliation treats
  force-rescan cycle resets as inert under measurement even if a caller
  bypasses every refusal. Measurement scan history rows now refresh their
  score snapshots after reconciliation — previously the refresh matcher
  keyed only on the frozen full-scan timestamp and silently no-opped,
  including on projects whose first-ever scan was a measurement. The scan
  gate reads one count dialect everywhere (folded lifecycle counts), and
  the status measurement-freshness line now prints even when scan metrics
  are unavailable — exactly the states it exists to explain.


- The scorecard's collapsed "Elegance" row now aggregates High/Mid/Low with
  the same weights the scoring pool uses (22/22/12 by default) instead of a
  plain mean, and placeholder rows are excluded exactly like the pool
  excludes them — the displayed aggregate now matches the score math
  instead of diverging whenever the three components differ.

- A first-ever narrowed scan is visibly scoped rather than presented as a
  complete, unqualified 100/100. Incomplete-only potentials abstain from the
  mechanical pool, and seeded zero placeholders on unmeasured state are kept
  off current-score surfaces. Review coverage fallback intersects claimed files
  with expected evidence instead of counting unrelated files. Repository
  coverage refusals name the capability-remedy, and jscpd's automatic npx
  fallback requires the operator-only `allow_jscpd_npx` consent (denied by
  default). False-positive detector/recheck semantics stay distinct from
  plan-level triage skips; a repeated detection is not proof that a
  false-positive resolution was verified.
- **Deferred-scan stamp correction runs before any pipeline reader.** The
  deferred/lifecycle stamp flip previously ran after the boundary pipeline
  had already consumed the pre-flip scan count, so exactly the scans where
  the queue drains made subjective-review and synthesis decisions from the
  stale count. The engine now applies the verdict correction the moment the
  boundary verdict is known — including on `--force-rescan`, whose verdict
  is known before the carry-forward reads the count.
- **Detector-cache saves are scoped to the runtime language.** A concurrent
  scan no longer reverts another language's freshly written detector-cache
  subtree: a targeted save writes only that language's subtree and ignores
  other-language slots in the payload.
- **Consolidated-sibling rotation rechecks the source bytes.** A writer that
  ignores the state lock in the window between the merge read and the
  rotation no longer has its update silently rotated into `.bak` — the
  bytes must still be the merged bytes, or the rotation is refused.
- **The embedded-config strip converges under any boot order.** A plain
  first config load (e.g. plugin discovery) no longer strands a legacy
  embedded `config` block: the strip now runs through `mutate_state` under
  the state lock, and any boot ordering converges on the next
  strip-enabled load.
- **Plan-detail path extraction is linear.** The enrichment regex
  backtracked quadratically on adversarial detail strings and mis-matched
  realistic paths (scoped packages, Windows backslashes, schemeless URLs,
  `++` suffixes). Extraction is now a single left-to-right scan with
  per-segment validation; those classes are pinned.
- **The local toolchain wins and npx fallbacks never install.** The
  TypeScript unused-import check resolves `node_modules/.bin/tsc` first,
  and every npx fallback (`tsc`, `eslint`) carries `--no-install`: the
  checks consider only what is already installed locally. The child-env
  spawn guard additionally treats conditional writes and env-removing
  mutations conservatively.
- **Scan summaries surface reconcile effects.** The queue-boundary
  reconcile now reports what it did in the scan summary — auto-clustered
  items, injected workflow entries, pruned stale entries, and flipped
  protected triage ids, one line listing each effect that occurred. The
  docs state the boundary split exactly instead of overpromising a
  completes-nothing contract.
- **`--review-after` wording states the exact semantics.** The threshold
  applies to the lifecycle scan count, resurfacing is evaluated at scan
  reconciliation, and only boundary scans advance that count. Autofix
  reports unmatched symbols after the save instead of before it.
- **Consolidated-sibling rotations drain inside the state lock.** Rotation
  queuing happens in the merge itself and the holding door drains while
  still holding the lock, so a lock-respecting writer cannot interpose
  between merge and rotation at all; the digest recheck now covers only
  lock-ignoring writers. A mutator that raises after queuing drops its
  rotations instead of stranding them.
- **`--review-after` on durable kinds is refused.** `--permanent` and
  `--false-positive` never resurface, so carrying a re-surface bound was
  accepted, stored, and announced while meaning nothing — the combination
  now exits 2 as bad input.
- **A failed tsc invocation records reduced coverage.** When
  `npx --no-install tsc` cannot run the compiler, the scan no longer
  silently reports zero unused findings — the failure raises into the
  same reduced-coverage record the missing-tool path produces, as
  documented.
- **Detail-path extraction handles authorities and glued paths.**
  Schemeless URLs with ports, userinfo, IPv4 hosts, or colon-glued
  authorities no longer surface as bogus in-repo paths; dotted directories
  like `My-App.app/...` extract again; `src/file.ts+src/other.ts` emits
  both paths; the scan stays linear.
- **The spawn-environment guard closes conditional and mutation holes.**
  Short-circuit/ternary conditional overwrites, `**` unpack sources,
  loop-carried post-spawn writes, unprovable-key env removal
  (`pop`/`popitem`/non-literal `del`), and annotated-assignment module
  aliases no longer bypass the child-env requirement.

### Changed

- **Skill document version reset to v1 for the 0.1.2 baseline.**
  `SKILL_VERSION` and the bundled `SKILL.md` stamp start at 1 after the
  pre-release counter ended at 53; future revisions increment monotonically
  from 1. Pre-0.1.2 installs with a higher stamp are treated as newer by
  `amussis skill install` and migrate once with `amussis skill install
  --force`.
- **Deterministic parallel scan phase execution (`AMUSSIS_SCAN_WORKERS`).**
  Independent detector phases now run concurrently across worker threads backed
  by a thread-safe `FileTextCache`, preserving deterministic phase-order
  aggregation; set `AMUSSIS_SCAN_WORKERS=1` to force sequential execution.
- Command handlers load lazily on lookup instead of importing all 21 command
  modules on first registry access.
- **Python smell results are cached across unchanged rescans.** The custom
  regex/AST smell phase stores its entries and checked-file count in the
  detector cache, keyed by file content, zone/config inputs, and tool hash;
  warm scans skip that analysis while the supplemental ruff run still executes
  and records reduced coverage. On the 200-module synthetic fixture, warm
  scans were roughly 0.2-0.3 s (~15-18%) faster than cold scans.
- **The plan now lives inside `state.json`.** State schema v7 embeds the plan
  under `plan`; legacy `plan.json` files fold into the unified document on
  load and are archived as `plan.json.pre-v7` after the first unified write.
  Plan and state writes share one lock and one atomic write, so the paired
  two-file transaction and its rollback path are gone. Existing `plan.json`
  checkouts migrate transparently on the next load.
- **Review preparation consolidates same-collector dimensions into family
  batches (pre-existing behavior, now pinned).** A default 20-dimension
  review produces at most nine investigation batches instead of twenty;
  family batching predates the accompanying test pin. Each dimension keeps
  its own evidence list, truncation count, and collector-error entry, and
  scope filtering still runs before consolidation. The blind packet remains
  the single reviewer input.
- **Skill guide enrichment wording corrected.** The guide and enrich prompt now
  require an extension-bearing slashed path such as `src/app.py` (extensionless
  paths, bare filenames, and URLs do not count); `SKILL_VERSION` is 52 and the
  bundled copy is synced.
- **Language presentation names three tiers.** Documentation now presents
  3 deep plugins (Python, TypeScript, Rust), 5 standard plugins (C#, C++,
  Dart, GDScript, Go), and 23 adapters; six adapters are structural-only and
  SCSS is linter-only.
- **Attestation is an operator audit note, not a magic phrase.** `plan
  resolve` / `plan skip` / triage confirmations no longer require the "I have
  actually … not gaming" wording or minimum character counts. A non-empty
  note describing the action is recorded verbatim; no command writes its own
  attestation, including the previously self-fabricated strategize
  confirmation. Meaningful structural validation is unchanged: required
  fields stay non-empty, cluster/dimension references must exist, enrich
  details must name a real path, and completion stays an explicit operator
  action. Attestation text is an audit record, not machine-verified truth.
- **Review imports no longer coerce fabricated findings.** Minimum issue
  counts and same-dimension issue requirements tied to a score are removed,
  so an honestly good repository can be reported without inventing defects.
  Subjective judgment presence, provenance/HMAC, drift and contamination
  checks, and payload well-formedness still apply.
- **The strict-score target is operator-scoped.** The effective target no
  longer falls back to the `target_score` persisted in repo-writable
  `state.json` — a scanned repo could lower its own completion gate. It
  resolves from the operator config (explicit runtime config wins), with the
  documented default otherwise; tampering with `state.json` no longer lowers
  the gate.
- **Judgment findings are always reachable in `next`.** Queue membership used
  to treat synthetic review/triage items as execution ownership, so once only
  those remained queued, security and other judgment findings never surfaced
  — deadlocking the documented loop. Judgment detectors now stay executable
  behind promoted trivia, judgment detectors rank ahead of all non-judgment
  detectors in natural ranking regardless of estimated impact, and an
  end-to-end honest cycle runs with zero `--force` flags.
- **Provisional subjective credit expires on every scan.** Expiry no longer
  waits for a queue-empty boundary (a never-empty queue made provisional
  scores permanent), and a malformed or zero expiry stamp now resets instead
  of silently extending credit.
- **An observe-only verdict no longer completes a finding.** A bare triage
  "false positive"/"exaggerated" verdict no longer flips a finding to
  `false_positive` or counts as organized; completion requires an explicit
  operator skip, and clustering the item re-queues it as genuine work.
- Scan state is a single per-project file: `.amussis/state.json` now holds
  every language's records, per-language scan metadata
  (``scan_metadata[lang]`` — path, stamps, counts, deferred counters),
  history, and the merged detector cache, replacing the per-language
  `state-<lang>.json` layout. Legacy per-language files are consolidated
  on load under the state lock (records union by id, per-language maps
  absorbed, audit logs appended identity-deduped, embedded settings
  absorbed target-first with operator-scope keys refused, the source
  rotated to `.json.bak`); unreadable siblings are left byte-identical and
  fail closed — ids they may own are never treated as absent. Loading a
  v4 document migrates its scan scalars into per-language entries in one
  transaction; explicit `--state` paths remain addressable.
- Issue ids are now position-free: the name segment is a pure content key
  (symbol, rule id, or message digest) — never a line or column number —
  so an edit that shifts lines no longer re-keys surviving findings. Two
  identical findings in one file disambiguate with an occurrence suffix
  (``#2``, ``#3``, … in line order). Loading a v3 state migrates ids and
  every live plan reference in one locked state→plan transaction;
  execution and commit logs, as history, are untouched.

- Scans are queue-safe and run anytime: the mid-queue scan gate (exit 3)
  and ``--measure-only`` are gone. A mid-queue scan is a full findings
  refresh with lifecycle effects deferred — plan-start consumption,
  phase advance, and skip resurfacing wait for the boundary scan that runs
  when the queue drains (provisional expiry is not deferred and runs on every
  genuine scan); ``--force-rescan
  --attest …`` remains the attested cycle reset that fires the boundary
  immediately. Deferred scans are recorded as such in state
  (``deferred_scans_since_boundary``) and folded out of lifecycle
  counts; measurement-era fields in existing files are still read.

- The implicit ``npx --yes jscpd@<pin>`` fallback is now deny-by-default and
  operator-scoped: a scanned repository can never enable it or cause a
  registry fetch, and only an operator who deliberately sets
  ``allow_jscpd_npx`` (attestation-gated,
  ``config set allow_jscpd_npx true --attest "…"``) can turn the fallback
  on. Installed ``jscpd`` resolution is unchanged.

- Scan output now always prints the full agent workflow instructions
  (`INSTRUCTIONS FOR AGENTS`) after a scan, in every environment. Previously
  the block printed only inside a recognised agent harness; elsewhere the
  scan printed a one-line reminder to set `AMUSSIS_AGENT=1` and rescan.
  That reminder is gone. To suppress the block, set `AMUSSIS_AGENT` to a
  false-y token (`0`, `false`, `no`, or `off`, case-insensitive); when
  suppressed, the scan prints nothing extra.
- Review evidence is now dimension-curated instead of family-identical.
  Dimensions sharing a collector family previously received the exact same
  ordered `evidence_files` list (on the measured pytest fixture, six
  dimensions each received 54 files — 67% of the codebase — byte-identical).
  Each dimension now reranks its family's pool by signals its own rubric
  judges (type violations for `type_safety`, pass-through wrappers for
  `abstraction_fitness`, cycle/deferred-import density for
  `dependency_health`, and so on) and keeps at most half the pool
  (at most 25 files);
  `evidence_files_truncated` counts every pool file the dimension did not
  receive. The 100-file family cap is unchanged. No scoring change: this
  only changes which files each reviewer is handed.
- Cross-dimension duplicate findings are now visible at review import.
  When two dimensions file near-identical summaries on the same file, both
  findings carry a `cross_dimension_flags` annotation in their `detail`
  and the import output prints a warning line. This is warn-only: both
  findings import and score independently, and duplicate merging remains
  the explicit `review --merge` decision (which never merges across
  dimensions).
- The authorization evidence collector now falls back to auth-pattern
  files when a corpus has no web routes, service-role usage, or RLS
  tables. `authorization_consistency` previously received an empty
  evidence list on route-less corpora even when files carried auth
  guard/usage signals; pattern-bearing runtime files now enter the list
  (strongest first), still subject to the same path filters.
- Engine-internal schema access now goes through typed contracts-layer
  ports (`engine.contracts.state_types`, `state_reads`,
  `coverage_types`, `plan_types`, `plan_annotations`) instead of the
  persistence-internal schema modules, which keep only defaults,
  repair, validation, and migrations. `engine.state_api` remains the
  engine-local umbrella over the ports. The facade bypass allowance
  for private state internals dropped from 259 to 29 pairs, upward
  layer edges dropped from 27 to 6, and the annotation-only cross-layer
  import cycle is gone. No behavior change: persisted formats and
  public doors are unchanged.
- The legacy `amussis.state` umbrella no longer re-exports 56 names that no
  module imports through it; every remaining name stays reachable through its
  canonical door (`state_io`, `state_ops`, `state_scoring`,
  `state_score_snapshot`). The shim surface is now pinned exactly by an
  architecture ratchet that fails on any new export or importer and on any
  removal that is not re-pinned in the same change.

### Added

- `amussis scan --measure-only` refreshes mechanical findings mid-cycle
  without lifecycle semantics: structural plan reconciliation still runs
  (rekey/resurface: resolved mechanics leave the queue, staleness markers
  still stamp; the boundary pipeline's subjective pruning waits),
  but plan-start scores are never consumed, no phase transition or
  postflight mark fires, the scan gate stays blocked, and provisional
  expiries wait for the next full scan. The lane is exempt from the
  mid-queue scan gate, conflicts with `--force-rescan` (exit `2`), and
  records a distinct `measure_only_scan_completed` progression event;
  `status` shows when the last measurement is newer than the last full
  scan. Use it for scan-verified proof of partial progress without
  draining the queue or force-rescanning.

- Temporal provenance is now visible where work is picked up: every
  concrete queue item in `next`/backlog JSON carries a `temporal` block
  (never-resolved vs reopened, first/last seen, last reopened moment,
  reopen count), the terminal item card, compact drill-in lines, and
  `plan queue` rows print the same label in words, and every reopen
  door (scan merge, manual reopen, holistic import) stamps
  `last_reopened_at` beside the existing reopen count. The narrative
  and `status --json` carry `score_temporality`: the live estimate
  already reflects fixes recorded since the last scan (resolves
  recompute the aggregates immediately), so the block counts those
  fixes and recommends a rescan to verify they stay fixed under
  re-measurement — it never claims the number is frozen at scan time.

- CI supply chain is pinned end to end: every GitHub Actions reference is a
  full-length commit SHA (version tag kept as a trailing comment),
  `requirements/ci.txt` freezes the full toolchain closure to exact pins
  including `pip` itself, the packaging smoke install runs under the same
  constraints, and Dependabot proposes weekly grouped updates for actions
  and pip. CodeQL runs again on push, pull requests and a weekly schedule.
  Test jobs publish counts to the job summary, artifact retention is bounded
  (JUnit 14 days, distributions 30), and a failed scheduled integration run
  opens a deduplicated issue.


- Workflow observability: every command attempt — success, gate refusal,
  usage error (including argparse-level bad flags), failure, interrupt —
  now appends a privacy-safe `command_attempt` event to progression.jsonl
  (command/outcome/exit code/machine error code only, never arguments or
  content; observability writes never change command behavior and never
  create `.amussis/`). New `amussis dev workflow` surfaces per-cycle
  friction metrics: attempts vs completions per stage, retry ratios,
  blocked-gate breakdown by error code, bookkeeping-vs-productive ratio,
  and cadence medians, as table or `--format json`.

- Rust subjective-review evidence deepened: abstraction-fitness reviews
  now receive measured structural signals — pass-through wrappers,
  delegation-heavy types, facade modules, type-shape clusters (51
  wrappers / 5 facades / 6 shape clusters as re-measured on the merged
  build — pre-repair counts shifted once constructor exclusion and
  depth-aware scanning landed — on a real workspace corpus that
  previously produced none) — and sibling-behavior context
  is populated from rust `use crate::`/`super::` imports instead of
  being empty for every non-python project.
- Plain `amussis next` now carries the phase context line (Mode/Why)
  that was previously hidden behind the undiscoverable `--explain`
  flag; the after-review sentence names the true successor chain
  (workflow, then triage, then execution) instead of teaching
  review-to-execute directly; `status`/`plan`/`backlog`/`resolve`
  tails surface triage state where they printed bare next-commands;
  `--validate-import` prints its own next step.
- Source discovery now respects `.gitignore` in git worktrees: untracked
  files matching ignore patterns (build output, vendored trees,
  fixture corpora like `.agents/`) are excluded from scans. Tracked
  files are never filtered — gitignore semantics do not apply to them —
  and non-git trees (tarball extracts, plain directories) discover
  everything as before. Symlinked scan roots are handled via resolved
  git detection. Default on; disable per project with `amussis config set respect_gitignore false`.

- README quickstart now carries grep-able machine checks (`amussis --version`
  install proof, scan exit-code semantics) and the canned agent prompt names
  the numeric target, the mid-queue review/rescan prohibitions, the exit-3
  gate-vs-blocker distinction, the blind-packet rule, and branch-first work.
- `amussis review --import --operator-attested --attest "..."` is the durable
  recovery path for a blind review prepared without
  `AMUSSIS_REVIEW_ANCHOR_KEY`, whose packet provenance can never verify
  under `--attested-external`: with an attestation containing `without
  awareness` and `unbiased`, the scores apply durably (never provisional,
  unlike `--manual-override`) on the operator's explicit vouching alone,
  the `workflow::import-scores` queue item clears, and the audit records
  mode `operator_attested` with the unverified provenance reason verbatim.
  It conflicts with `--manual-override` and `--attested-external`; the
  HMAC-anchored path remains the stronger default.
- Review packets now carry a measurable evidence manifest: each batch for a
  mapped scored dimension lists the canonical project-root-relative files
  that dimension is expected to read (`evidence_files`, with
  `evidence_files_truncated` when the per-batch cap dropped entries and
  `evidence_collector_error` when collection failed), constrained to the
  resolved project and review scope. Custom/unmapped dimensions have no
  evidence keys; the full-sweep batch declares its scope and scoped file
  count instead of listing files. Batch content is part of the blind packet,
  so its bytes change — a review prepared before this
  addition must be re-prepared before import.
- Review imports accept three optional top-level keys: `reviewed_packet`
  (`packet_sha256` identifying the exact blind packet reviewed),
  `dimension_coverage` (per-dimension `files_read`, validated fail-closed
  against the project root — absolute, `..`, and out-of-containment paths
  refuse the import, and `--allow-partial` drops only the invalid entries
  with stderr warnings) and `runner_usage` (display-only per-batch model,
  token, and wall-time metadata; never scored). Valid `files_read` spellings
  are canonicalized to the resolved file identity, so symlink aliases and
  doubled separators measure as the single physical file they name. The
  packet's frozen evidence instead keeps its prepare-time spelling —
  resolution is used only to prove containment — so a path retargeted by a
  later symlink cannot drag the expectation onto whatever the reviewer
  happened to read. The
  import records the packet's expected evidence count and list alongside
  the self-report by treating the supplied SHA-256 as a content address
  over the immutable blind packets retained under `.amussis/review_packets/`
  — never the mutable `query.json` artifact — so a `status`, `next`, or
  re-import between prepare and import cannot break the join, and a packet
  a later prepare superseded still joins its own exact evidence. Absent
  identity stays silently unknown; malformed or conflicting identity
  (including two disagreeing valid-format values) and identities naming no
  retained packet degrade to unknown expected evidence with a stderr
  warning instead of a false join. When `AMUSSIS_REVIEW_ANCHOR_KEY` (32+
  characters) was set at prepare time, a supplied `provenance.packet_hmac`
  is recomputed over the exact retained packet bytes with the operator key
  — never compared against a mutable recorded digest — and a mismatching
  or unverifiable HMAC degrades to the same honest unknown.
- `amussis review --coverage` inspects the persisted self-report read-only:
  expected files, files read, overlap percentage, whether a real assessment
  exists, and the last import per dimension; `--format json` emits the
  machine envelope. Once project/language resolution succeeds, it exits `3`
  before the first scan and `0` with an honest empty table when no review
  has imported coverage yet. Coverage is self-reported by reviewers, not
  proof of reading.
- `next` JSON, plan-cluster summaries, and `next --explain` now explain
  recorded `depends_on_clusters` relationships and `dependency_order` context,
  alongside cluster priority and execution status. Cycle warnings cover every
  member of a multi-cluster strongly connected component with one valid witness
  cycle, which need not visit every member; direct-self and unknown-name
  diagnostics retain their existing behavior, and shared acyclic dependencies
  remain silent. This is informational only: it does not substantively change
  ranking or blocking or introduce a scheduler, and it provides no
  priority/queue-order, readiness, wave-count, parallel-safety, or
  resolve-completion guarantee.

### Changed

- Subjective dimensions are no longer queue work: the synthetic
  `subjective::<dimension>` queue rows are retired. Dimensions surface
  as canonical `subjective_review::.::<dimension>` assessment requests
  in state (complete by re-review import) and dimension health in
  `status`/score output. `plan resolve`/`skip` on a retired id now
  refuses with the re-review door instead of printing success for work
  that never existed; saved plans drop retired rows at load. Scan
  preflight still blocks plain rescans while review work is owed —
  with one exception: a queue reduced to stale re-review requests
  with a pending provisional expiry rescans so provisional scores can
  expire through the normal door (unassessed initial reviews and
  mixed queues still block; `--force-rescan` remains the attested
  door for everything else). Initial reviews lead the queue ahead of
  objective work on a fresh boundary, and a trusted import's
  completion marker suppresses synthesized requests for that scan so
  a finished review is not reopened by synthesis.
- Clean-scan carryover now keys on the detectors the scan actually
  declared and executed: a detector deselected between scans no longer
  keeps confirming last scan's inventory, and a crashed detector phase
  leaves its real issues open instead of resolving them. Both arms are
  active in production scans (`declared_detectors` plumbing).
- Focused-cluster guard relaxation (skill v38): with `amussis plan focus
  <cluster>` set, members of the focused cluster may resolve in any order —
  focus is an explicit operator scoping decision, so intra-cluster ordering
  rituals (per-member `reorder … top`) are no longer required. Everything
  outside the focused cluster remains fully guarded; `reorder` remains the
  tool for reprioritizing the plan itself. SKILL.md now teaches focus vs
  reorder by intent.
- Agent-instruction visibility: outside a recognised agent harness `scan`
  prints a one-line stderr reminder to set `AMUSSIS_AGENT=1` instead of
  staying silent, and the README quickstart/prompt now prefix the first
  scan with `AMUSSIS_AGENT=1` so the workflow instructions print in any
  harness. The `review --prepare` unsigned-packet warning now states the
  consequence plainly: findings still import, but assessment scores can
  never verify without the HMAC anchor key, so they can never be imported
  as trusted scores and the score-import queue item becomes unresolvable —
  set `AMUSSIS_REVIEW_ANCHOR_KEY` before reviewing.

- Documentation-only clarification of the review-evidence trust model in
  `docs/reference/trust.md`, `docs/SKILL.md`, and `docs/reference/cli.md`: a blind
  packet's SHA-256 is a content address over bytes retained under
  `.amussis/review_packets/` — a directory inside the scanned tree that a
  local writer can plant or a repository can commit into a clone — so the
  unkeyed coverage join binds those exact bytes but never proves the
  operator prepared them, and stays self-reported display-only metadata
  rather than evidence of reading, understanding, or assessment trust.
  Packet authenticity requires the operator-held `AMUSSIS_REVIEW_ANCHOR_KEY`
  plus a correct `provenance.packet_hmac` (or `reviewed_packet.packet_hmac`),
  recomputed over the exact retained bytes; the HMAC stays optional. No
  behavior, schema, or migration change.
- Scorecard PNGs are now branded editorial health reports: an
  equal-weight Overall / Strict / Verified strict triptych with
  threshold bars (passing line 70 and excellent 90 marked inside the
  track), a dimension truth table carrying Failing, Overall, Strict,
  and Verified values side by side with a lower-is-better cue,
  tabular one-decimal numerals, a stated count of subjective
  dimensions that await review, honest `N/A` channels and cells when
  nothing is measured (whole-report renders included), and a single
  hairline rule + square-corner edge language with semantic color
  confined to bar fills. They still render with Pillow 9's
  Latin-1-only default bitmap font when no system TrueType font is
  available, normalizing report punctuation and escaping unsupported
  project-name codepoints instead of crashing.
- `next --count` now validates its value at argument parsing with the same
  `positive_int` rule as `backlog --count`, so zero and negative counts are
  refused immediately (usage exit 2) instead of after state is loaded.
- Review diagnostics that are not payloads (follow-up-scan deferral
  notices, plan-sync degraded notices, assessment-import mode lines)
  now print to stderr; stdout stays payloads-only.
- Review path-token validation now raises `UsageError` and drops the
  literal `Error: ` prefix from its messages (still usage exit 2), and
  the `next` render wrappers collapsed into their `render_workflow`
  call sites with no output change.
- `config unset <scored-lever>` now stamps and persists
  `needs_rescan` before popping the operator value, so a failed or
  skipped rescan can never leave a changed pass mark without its
  staleness disclosure.
- Python smell detectors now walk `except*` handler bodies
  (`ast.TryStar` is not an `ast.Try` subclass, so code after a
  raise inside `except*` blocks was previously skipped); covered
  red-to-green by `test_code_after_raise_in_except_star_block`.
- The `treesitter` and `scorecard` extras pin a floor of 0.25
  (both had drifted to APIs requiring it; 0.21 no longer imports).
- The `treesitter` extra now tracks the verified tree-sitter-language-pack
  1.x line (`>=1.29,<2.0`); the `<1.0` cap targeted the early Rust rewrite,
  whose course changed to host-native passthrough. The zig and nim
  tree-sitter specs were rewritten for the newer grammars' standardized
  node names. The CI toolchain moved to PyYAML 6.0.4, twine 7.x and
  mypy 2.x.

### Removed

- Synthetic `subjective::<dimension>` queue rows and the subjective
  deferral pacing built on them (`subjective_defer_meta`, the
  `auto/initial-review` / `auto/stale-review` mirror clusters):
  dimensions are assessment requests in state, completed by
  re-review import, never queue rows.
- The external LLM-runner adapter layer: `amussis review --run-batches` (and
  its `--runner`, `--parallel`, `--only-batches`, `--import-run`, batch
  timeout/retry/heartbeat flags), the external review session flow
  (`--external-start`, `--external-submit`, `--external-runner`,
  `--session-id`, `--session-ttl-hours`), and the automated triage stage
  runners (`amussis plan triage --run-stages`, `--runner`, `--only-stages`,
  `--stage-timeout-seconds`). The deterministic review flow remains:
  `amussis review --prepare`, review the batches, then
  `amussis review --import issues.json [--scan-after-import]`; triage is
  manual again, with `--stage-prompt <stage>` printing each stage's prompt.
- The orphaned `intelligence/review/batch/` subsystem (2,115 lines:
  batch core models, parse, normalize, merge, scope, scoring), which
  had zero production importers after the LLM-runner removal, is
  deleted along with its four test files; `review --prepare` and the
  import door are the sole batch paths.
- **BREAKING — agent-steering integration removed.** Amussis no longer
  steers the running agent: the Hermes loopback control-API transport
  (`amussis dev test-hermes`, model switching, autoreply, task handoff), the
  lifecycle transition messages (printed guidance blocks re-injected as user
  messages), and the `amussis directives` command are deleted. The
  integration paradigm is `docs/SKILL.md` alone, agent-agnostic. The
  config keys `hermes_enabled`, `hermes_models` and `transition_messages`
  are removed from the schema and from operator scope; a project or
  operator config still carrying them loads with the keys silently dropped
  and one stderr note naming them — delete the keys from your config files
  (they do nothing now). Product-authored guidance boxes printed by
  `next`, triage confirmations and `resolve` (`print_user_message`) are
  unaffected.

### Fixed
- Quarantined review findings now count against the score in every mode (they were silently score-free, letting reviewer omission launder open debt out of the strict score).

- Rust scans reuse one stripped/masked text view per file across all
  detectors in a scan (scan-scoped cache keyed by path + mtime/size,
  plus an identity cache for in-memory bodies): the 5,001-file bench
  aggregate on the 5,001-file bench corpus measured ~15s.
- Queue surfaces agree again after the dimension retirement: the
  breakdown counts canonical requests as subjective work, scan
  summaries name the served initial review first, and initial reviews
  rank ahead of plan-positioned objectives on a fresh boundary.

- Score-channel correctness (verified-only debt and coverage-scaled pool): verified-only debt now gets
  a synthesized denominator (an unverified `fixed`/`false_positive` with no
  published potential previously scored verified 100.0 with no integrity
  warning); the verified ≤ strict ≤ lenient aggregate ordering now holds even
  for present-but-corrupt dimension fields (aggregate clamp; recorded values
  untouched); `compute_score_bundle` aggregates exclude placeholder weights
  and read the documented 100.0 on an empty inventory instead of 0.0, and
  materialization no longer mutates the caller's bundle; by-language averages
  share one common subset so display cannot manufacture verified > strict;
  `compute_score_impact` refuses the verified channel until verified
  detector payloads exist. The subjective pool fraction is now scaled by
  assessed coverage (`0.75 * assessed_weight / 123`, remainder to mechanical;
  all-20-assessed keeps 0.75 exactly), so a single low-weight review nudges
  rather than claims the budget — this changes headline scores for partially
  reviewed projects (e.g. one naming-quality review at 80 now reads 99.8 with
  a clean mechanical 100, not 85.0). `docs/scoring.md` documents the
  coverage scaling, the `test_coverage` confidence exemption, partial-scan
  monotone-max denominators, and partial-pool renormalization.
- Scan-merge precedence (operator disposition > tree evidence > absence
  inference) held end to end: attested `fixed` reattribution of a verified
  `auto_resolved` record now preserves its verification instead of
  downgrading it to unverified; clean-zero carryover no longer confirms
  globally deregistered detectors and can be bounded by the scan's declared
  phase set; the `--force-resolve` help text now states its confirmed-only
  semantics; exclusion stamps clear contradictory suppression state and the
  second exclusion guard carries the import-only exemption; merge and
  scoring agree that `file == "."` is in-scope, and lang-less records are
  skipped by lang-scoped scans rather than processed by every language;
  wontfix corroboration no longer clobbers the operator's note; legacy
  backfill no longer manufactures verified kinds from free-text notes
  without evidence; semantic corrections treat `None`/`""` scan scopes as
  full scans. Lang-less legacy records are now skipped (counted as
  other-language) by lang-scoped scans instead of being
  disappearance-processed under whichever language ran first.
- Agent-workflow ergonomics (skill v35): the queue-order violation remedy
  and `next` cluster cards now name `amussis plan focus <cluster>` (the
  view-scoping command); the
  two contradictory `--force-resolve` bypass spellings are unified to
  `--force-resolve --note "<50+ chars>" --confirm` at both gates; the
  triage stage-prompt CLI reference shows the `--stage` + `--confirm`
  two-step form (a `--stage --attestation` record never confirmed its own
  stage) and the handler honors an output-only mode for orchestrator-run
  subagents; `next` narrative now resolves the configured strict target
  (operator config was ignored, falling back to 85); scan prints
  `INSTRUCTIONS FOR AGENTS` matching SKILL.md plus a minimal stdout
  pointer outside agent harnesses; `plan commit-log record` with nothing
  to record now exits 3 with a remedy (checked before HEAD detection)
  instead of silent success; strategize refuses invented focus-dimension
  names and reports replaced trends in its summary; `--show-requirements`
  no longer claims a coverage-ledger heading check that does not exist
  and states zero-issue vacuity; `dev workflow` reclassifies `focus` as
  productive and carries the top blocker message per stage. SKILL.md
  documents `AMUSSIS_ROOT`, the `--force-rescan` hatch, and the unified
  bypass; `docs/reference/cli.md` gains the `dev workflow --format json` row.
  Note: the `--stage-prompt-output-only` parser flag and the funnel-side
  blocker-message capture are not yet implemented.

- Scan trust hardening (tool resolution and symlink containment): scanning a Rust workspace now
  prints a preflight warning listing `build.rs` scripts, proc-macro
  crates and `.cargo/config.toml` — `cargo clippy`/`check`/`doc` execute
  that code exactly like `cargo check` (documented in the trust model and
  README; the warning is not a consent gate). Every bare tool
  lookup (`cargo`, `git`, `gh`, `npx`, `jscpd`, `tsc`,
  `clang-tidy`, `cppcheck`, generic shell tools) resolves through
  `resolve_tool_path` outside the scanned tree on all platforms — a
  repo-planted binary at the scan root can no longer win via Windows
  cwd-first lookup, including the shell-metachar arm whose leading tool
  is rewritten before the shell runs; unresolvable bare names fail closed
  as `tool_not_found` without executing. The `npx jscpd` fallback is
  pinned to `jscpd@5.4.3`. The progression log door refuses symlinked
  directory/file/lock, opens with `O_NOFOLLOW`, and fsyncs each append.
- Scan performance (duplicates): the near-duplicate pass now bucket-prefilters
  candidates by token-prefix overlap instead of enumerating every pair in the
  1.5x LOC band, so cold scans on function-dense workspaces no longer scale
  quadratically (measured cold dupes on a 5,000-function adversarial shape:
  ~104 s → ~0.2 s, identical clusters). Cache-cap truncation of near pairs is
  now surfaced as reduced `dupes` coverage instead of silently diverging
  between cold and warm scans.
- Scan performance (cargo): the cargo clippy/check/rustdoc phases now launch
  as one serialized background task at scan start (cargo's target-dir lock
  serializes concurrent builds anyway) and are consumed at their phase slots,
  hiding warm-rescan trio latency behind the Python phases. Each cargo
  subprocess still runs exactly once per scan.

- Test-hermeticity and meta-gate hardening: subprocess children spawned
  in-tree by the suite are now refused at spawn time unless explicitly
  marked with the sandbox env (tmp-rooted and marked children unaffected);
  hardlink creation checks the source end like rename; the sandbox pointer
  follows the submitting context (ContextVar) instead of a module global,
  so worker threads read their own test's sandbox; a missing test helper in
  an installed wheel now fails loudly instead of degrading silently; the
  integrity meta-gate scans helper functions for vacuous assertions
  (live violation fixed), resolves aliased pytest skip spellings, refuses
  zero-assertion tests (56 converted to behavioural asserts), and reverse-
  checks module skip entries (one blanket entry split into per-nodeids);
  the skip-manifest command probe allowlist is now full command strings
  (`cargo clippy --version` only) with a contradictory-condition guard and
  recorded sibling-param excuses; the mypy ratchet skips redundant
  per-package re-runs for allowlisted zero-budget packages and censuses
  top-level packages; the facade lint now judges string-literal
  ``importlib``/``__import__`` targets; registry reset fixtures restore
  state in ``finally``. ``os.ftruncate`` on an integer descriptor is
  resolved through ``/proc/self/fd`` as a cheap partial close (documented
  residual: ``os.write``/``mmap``/C-level channels on pre-opened
  descriptors remain outside the audit hook).
- Rust diagnostic identity and namespaces: clippy, cargo-check and
  rustdoc diagnostics now partition by code namespace (one compiler error
  mints one item in one detector instead of up to three across two score
  dimensions), every tool diagnostic carries a stable per-diagnostic entry id
  (`{code}@{line}:{column}`) so same-line diagnostics no longer collapse onto
  one work item, scored Clippy runs the project's own lint config (forced
  pedantic/cargo/restriction groups moved to the zero-weight tier-4
  `clippy_pedantic` backlog detector, D-B), `cargo_error` tier aligned to the
  catalog (2), restriction lints exempt in every non-production zone,
  `--all-features`-only failures classified at lower tier, and scans with no
  enclosing `Cargo.toml` report reduced coverage instead of a false clean zero.
- Rust coverage honesty: owner-promotion no longer credits every plain `mod`
  sibling a crate root declares because one sibling was tested (`#[path]`
  siblings keep the motivating bin promotion); `#[tokio::test]` /
  `#[async_std::test]` / `#[rstest]` / `#[test_case(...)]` now count as test
  functions; inline-test and entrypoint checks run on comment/string-masked
  text so commented-out tests, trait `fn main` declarations, and string
  mentions cannot credit a file; coverage `use` resolution no longer falls
  back to the crate root for unknown own-crate paths; an explicit `#[path]`
  that misses the production set no longer credits a conventional sibling.
- Rust extractor/policy parsing: lifetime apostrophes (`&'static str`) no
  longer swallow braces into the next function (shared lifetime-aware char
  helper); parameter splitting is depth-aware (tuple/fn-pointer types);
  block readers match on masked text so `pub fn` inside strings/comments
  cannot mint detector blocks; multi-line attributes are collected with a
  delimiter-aware walker; `#[repr(C, packed)]` / `#[repr( C )]` are
  recognized as FFI surfaces.
- Rust policy detectors: `rust_future_proofing` is gated to publishable
  AND versioned packages (was flagging 100+ findings/workspace on
  unversioned/private crates); entries carry a tier-4 label only —
  scoring policy still derives from the catalog, so no zero-weight
  claim is made; `rust_error_boundary`
  panic-path covers plain `.unwrap()`/`.expect()` as its summary claimed
  (infallible `write!().unwrap()` stays silent); `rust_thread_safety`
  credits member-crate `crates/x/tests/` corpora; `rust_feature_hygiene`
  ignores feature refs inside strings/raw strings and credits workspace
  optional deps, dev-dependencies, and target-specific optional deps.
- Rust performance: detectors route through a scan-scoped (raw, stripped,
  masked) text cache with stat-fingerprint revalidation; the dependency
  graph strips/masks once per file and hoists per-file context + alias
  index out of per-spec resolution.
- Queue completion authority: scan/import reconciliation can no
  longer silently complete or resurrect queue-tracked work. Log-replay
  normalization now suppresses superseded/skipped ids, autofix resolves
  through the living-plan path, manual cluster add and reorder refuse
  skipped/protected ids instead of corrupting save validation, durable
  skips are never downgraded or superseded implicitly, deferred members
  block step auto-completion, review-import prunes write superseded
  records, user-modified clusters survive detector sync, phase cleanup
  prunes promoted ids and focus, the frozen triage scope fails closed on
  corruption and is write-once per run, and backlog dispositions no
  longer reopen already-resolved ids or respawn a full mini-triage per
  small batch.

- CLI contract hardening (exit codes, streams, machine output): a closed
  stdout pipe or full disk now exits `1` with one stderr line instead of a
  traceback; a dead stderr never masks the taxonomy exit code (2/3 stayed
  2/3 instead of collapsing to 1); `LockTimeoutError` keeps exit `3` at
  every transaction/config write boundary instead of being rewrapped to
  `1`; the machine `error.code` now derives from the final exit code
  (`usage` no longer answers `failure`); `status --json` emits its error
  document for flag/language refusals too; `review --prepare` with no
  files at the path exits `2`; bare `amussis` exits `2` with help on
  stderr (`--help` unchanged); colour gates on the stream each line is
  written to. New machine surfaces: `plan resolve --json` (resolved ids,
  gate, next command), `status --json` `strict_target` block, and
  `dev workflow --format json` refusal documents; `--format json` on
  non-coverage `review` modes is refused (exit `2`) instead of silently
  ignored. See `docs/reference/cli.md`.
- Review-import integrity (skill v34): unreported holistic findings now
  **quarantine** instead of being silently stamped fixed (new canonical
  `quarantined` status; `--resolve-missing` or a full-sweep import meeting
  the coverage gate confirms fixed; re-reporting reopens). Provisional
  manual-override scores expire at the second scan after import, so
  `--scan-after-import` no longer self-defeats, and provisional verdicts no
  longer cover dimensions for auto-resolution. The legacy `scores` payload
  spelling normalizes to canonical `assessments` with a recorded warning —
  an unknown score-bearing spelling now refuses loudly instead of silently
  importing issues only (field evidence: a full re-review cycle whose
  scores never reached durable state while the import reported success).
  Bare-string `evidence`/`related_files` normalize to one-element lists
  with a recorded warning. Trusted/attested imports now require a
  non-empty `dimension_judgment` per assessed dimension and the
  above-85 `issues_preventing_higher_score` note (85.0 exactly exempt).
  The blind packet is now an allowlist transform: retrospective history,
  prior finding counts, defer metadata, dimension contexts, scan-evidence
  and existing-issue sections no longer reach the blind reviewer.
  `reset_on_scan: false` now protects existing keys from scan reset, and
  import outcomes surface quarantined ids, per-dimension
  prev_score/delta, and the stale-weighted share.
- Documentation contract (skill v33): the SKILL Phase-2 triage examples now
  pass the gates they document — every stage points at
  `plan triage --stage-prompt <stage>` with its required block (observe
  `- hash:` verdict entries, reflect `## Coverage Ledger` accounting every
  open review issue exactly once, enrich `--detail`/`--issue-refs`/`--effort`
  with existing paths, sense-check `## Decision Ledger`), instead of
  one-line summaries that failed every gate; the enrich vagueness rule is
  stated correctly (under 80 chars **and** no path). README and SKILL Phase 1
  now require setting `AMUSSIS_REVIEW_ANCHOR_KEY` (32+ chars, operator
  environment) before the first scan/review. The review output contract
  documents the fail-closed list-type rule for `evidence`/`related_files`
  (non-empty lists, 100-entry / 4000-char caps), the importer-optional packet
  extras (`dimension_judgment`, `context_updates`,
  `issues_preventing_higher_score` above 85), and narrows `provenance`
  "every field mandatory" (`packet_path` falls back to the legacy packet).
  `docs/reference/cli.md` corrects the `query.json` row (read-only commands such
  as `status`/`next` rewrite it); `--operator-attested` × `--allow-partial`
  is documented as a refusal in SKILL, `cli.md` and `trust.md`, alongside the
  full six-key `config set` refusal list; the `script` zone is documented as
  scored but finding-removing and attest-gated. Execute docs name
  `plan reorder <cluster-or-item> top` as the remedy for a queue-order-guard
  refusal when working a cluster out of order (`plan focus` scopes display
  only and does not bypass the guard).
- Score honesty: a missing verified-strict score no longer inverts the
  score tuple. A dimension persisted without `verified_strict_score`
  (a legacy payload, or one the carry-forward path did not backfill)
  resolved its missing verified value to the lenient `score` instead of
  the strict value, so the verified aggregate exceeded the strict score
  it verifies (100.0 verified vs 40.0 strict in the reproducer). The
  aggregate now falls back down the ladder — verified reads strict,
  strict reads lenient — and the carry path backfills the missing keys
  so the persisted row states the same value. A *present-but-corrupt*
  field keeps its documented per-field 0.0 in its own channel only, so a
  corrupt strict beside a readable verified (or a corrupt lenient beside
  a readable strict) can still invert the aggregate; recorded values are
  not rewritten to manufacture an ordering. Separately, a subjective
  assessment whose `score` cannot be read as a 0-100 number (missing, a
  string, `null`, out of domain) is now a placeholder (unmeasured, zero
  weight) instead of a measured 0.0, so one corrupt review file no
  longer costs up to the full 75-point subjective budget of the
  headline; a readable `0` stays a measured zero.
- Trust boundary `hermes_enabled`, `hermes_models` and
  `transition_messages` are now operator-scoped. A scanned repository's
  `.amussis/config.json` could previously enable the Hermes control API,
  choose the models switched mid-run, and inject transition messages that
  are printed as guidance and re-sent as user messages to the operator's
  running agent. Project values for the three keys are now ignored
  (operator value or schema default); `directives set/unset` writes them
  in operator scope, and `config set` refuses all three with a pointer
  (edit the operator config for the Hermes keys).
- Blind-review leak the full score-carrying packet is no longer
- Blind-review leak: the full score-carrying packet is no longer
  written beside the blind packet in `review_packets/` (it has no on-disk
  reader — prepare republishes the in-memory packet as `query.json` — so
  it is not written at all), and the blind
  transform strips score anchors recursively — nested
  `score_snapshot`/`strict_target`/`strict_score` keys inside batches,
  review context and dimension contexts no longer reach a reviewer.
- Cluster completion now happens at the disposition write instead of
  only at the next scan: permanently skipping (or false-positive
  marking) the last open member of a manual cluster transitions it to
  `done` immediately, and reopen/unskip/backlog symmetrically
  reactivate a `done` cluster that gains a genuinely open member.
  Previously such a cluster stayed `active` with zero open issues and
  swept into triage enrichment as stale-active history, forcing bulk
  re-enrichment of completed work. The scan-boundary reconcile, the
  resolve living-plan, and the skip/unskip/reopen/backlog write doors
  now share one completion rule (canonical resolved set plus
  durable-skip inertness; missing members block completion), and the
  frozen-scope enrichment gate independently excludes zero-open
  clusters even if their status is stale.
- Score honesty: degraded tree-sitter coverage is now recorded, and
  narrowed rescans can no longer inflate the headline. When the
  `amussis[treesitter]` extras are absent, the AST-smells,
  responsibility-cohesion and unused-imports detectors (and, in degraded
  form, tree-sitter complexity signals and function extraction) now
  persist `reduced` scan coverage with distinct
  `treesitter_extras_unavailable`/`treesitter_extras_regex_fallback`
  reasons and install remediation, instead of reporting full/1.0 for
  detectors that never ran. Headline strict/overall scores are computed
  over the full known-open inventory — carried out-of-scope findings
  stay counted until explicitly excluded — so rescanning a subdirectory
  no longer raises the score by washing debt out of the calculation;
  denominators from a narrowed scan are preserved until a full-scope
  rescan, and a scope narrowing prints a loud disclosure with the
  carried count in the scan output itself.
- Scan cost governance: whole-workspace rustdoc now runs as one
  consolidated `cargo doc --workspace` invocation with per-package failure
  attribution preserved (measured -29% cold / -92% warm at 12-crate scale,
  identical finding sets) instead of one cargo invocation per package; the
  rustdoc phase gains a hard time budget
  (`AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS`, default 600s) enforced across
  metadata + all invocations, degrading to honest reduced coverage on
  exhaustion instead of burning N x 120s; jscpd warm invocations skip the
  npm registry re-check (~34% less npx overhead) unless the operator sets
  their own offline preference.
- Review-import packet-sha binding integrity: `--validate-import` now
  refuses a malformed/ambiguous or unretained packet identity instead of
  printing success, and a degraded import join never downgrades already-
  known coverage expectations to unknown. Triage observability: cluster
  mutations now log the actual operations (kind/step/hashes/changed) —
  identical no-op updates are distinguishable from real enrichment, and
  the enrich gate counts only mutating updates (legacy markerless entries
  still count so in-flight plans are not stranded).
- Triage ledger consistency: the reflect validator and organize gate now
  share one disposition accounting (observe auto-skips no longer cause an
  exit-3 refusal on correct triage work — the first-cycle blocker found
  in end-to-end validation); temporary deferrals no longer inflate
  coverage (they are deferrals, not dispositions), and the coverage
  display label reads dispositioned rather than in clusters.
- Clean-zero auto-resolve: a detector reaching zero findings on a clean
  run now auto-resolves its open items with evidence-backed
  `resolution_kind` instead of leaving them open forever under a
  perpetual transient warning — strict stops charging for fixed code
  and verified credits the scan-established resolution; the suspect
  guard still protects against genuine tool failures. Genuine fixes no
  longer render as scope-shrink in scan attribution.
- Tool-level exclusion threading: ruff and jscpd no longer re-scan
  gitignored trees that discovery already excludes — the computed
  ignored set is threaded through the runtime seam into ruff's
  `--exclude` and jscpd's `--ignore` (absolute scan-root-anchored
  globs, since jscpd suffix-matches relative patterns and would
  over-exclude tracked same-suffix files — collision-pinned).
  Measured effect on an 84-file workspace with a large ignored tree:
  jscpd phase >180s (timeout) → 0.3s.
- Triage-chain friction traps repaired: a trailing `- cluster:` block in
  observe/reflect reports no longer overwrites and silently drops the
  final verdict entry (data loss); confirm citation errors name the exact
  accepted forms (full ID, unambiguous bracketed prefix, bare hex); the
  organize stage's dashboard shows the gate-identical cluster-op count
  instead of over-demanding with historical clusters; bare decimal-like
  tokens (0.95) no longer parse as evidence file paths.
- Triage now surfaces at the moments the lifecycle requires it: the
  import footer prints triage guidance after every review import in
  correct queue order (previously suppressed whenever workflow items
  were injected — the documented normal path); first-cycle staleness
  detection no longer chicken-and-eggs the TRIAGE RECOMMENDED banner
  (with no baseline, open review issues ARE the untriaged delta);
  create-plan injection is no longer starved by the just-imported
  review items themselves; `review --prepare` step 9 teaches
  import → workflow → triage → execute instead of skip-to-fix; scan
  output names the lifecycle chain instead of framing `next` as the
  whole workflow.
- Review import hardening: `related_files`, `concern_file`, `reviewed_files`,
  and the per-file `file` field now get the same project-containment
  validation coverage paths already had (outside paths refused strict,
  dropped with warning under `--allow-partial`); out-of-project files are
  never hashed into the review cache, hashing reads only regular files
  up to a size cap streamed in chunks (a hostile or buggy payload can no
  longer hang or exhaust memory via device files or huge paths); text
  fields are length-capped at the import boundary.
- Clippy/rustdoc pipeline mechanics repaired: repeated diagnostics no
  longer collapse distinct facts into one item (per-fact IDs for
  workspace lints, dedup by code+message-text instead of rendered text),
  findings now carry their structured detail (lint code, column, snippet,
  suggestion) into stored state and `show`, auto-clustering keys on the
  true lint code producing per-lint clusters instead of one mega-cluster,
  and test-zone files are exempt from restriction lints whose strictness
  targets production code. Measured on a real cold-cache workspace: clippy
  findings 453 → 280 with every item actionable.
- Rust autofixers no longer corrupt code while reporting success: `crate-imports` now rewrites only detector-confirmed leading tokens on comment/string-masked text (sibling path segments sharing the crate name, `use`-shaped text in raw strings and comments are preserved — previously build-breaking); `cargo-features` detects the features table via parsed TOML (no duplicate `[features]` for variant headings), refuses unparseable manifests, and never mutates a manifest that does not own the file (previously broke virtual workspace roots); `readme-doctests` warns that `cargo test --doc` must be run after harness injection.
- Rust scan warm cost: `find_workspace_root`/`_load_toml_dict` were
  re-walking ancestors and re-parsing TOML on every use-spec resolution
  (~19.5k TOML parses for an 84-file workspace; test_coverage was 68% of
  scan time). Both are now memoized with stat-fingerprinted keys
  (self-invalidating on edit/create/delete; missing/unparseable never
  cached; callers get isolated copies) — resolution path measured
  6.2s → 2.1s with `tomllib.loads` calls 23,340 → 7 on the probe harness.
- Cluster drill-in truthfulness: `amussis next --cluster <name>` / `plan queue --cluster` for a cluster with no members in the execution queue (e.g. planned-only) previously rendered the cluster header over unrelated queue items with exit 0; it now renders a truthful empty state naming why. Printed resolve guidance states the 50-character note minimum, and the rescan tip no longer recommends a scan command that is gated while the queue is non-empty.
- Review evidence collection repaired for `test_strategy` and
  `api_surface_coherence`: rust's relative-keyed dep graph is now
  resolved through the tolerant lookup (critical-untested and structure
  contexts were silently always-empty for rust), test-zone files are
  surfaced as evidence for `test_strategy` only (its rubric is
  unreviewable without reading tests; the production-only bar stands
  for every other dimension), and the `review_api_surface` hook gained
  an additive `definition_files` key — implemented for rust and python —
  feeding API-surface evidence capped at 30 files selected breadth-first
  across directories for a representative consistency sample.
- Review auth context no longer fabricates Postgres Row-Level-Security
  findings for non-Postgres projects: `CREATE TABLE` detection (e.g. in
  rusqlite/SQLite code) only feeds `rls_coverage` when the scanned corpus
  shows Postgres-family affinity (driver/client markers or existing
  Postgres RLS syntax); previously every table was reported as missing
  RLS even where the concept does not exist.
- `review --prepare` never told the orchestrating agent how to build
  the `provenance` block trusted imports require: `kind`/`blind`/`runner`
  were undocumented anywhere, and `packet_path` was never mentioned —
  yet without it the importer looks for the packet at a legacy flat path
  prepare no longer writes, so `--attested-external` could not succeed by
  following the printed instructions. Prepare now prints the exact
  provenance block with real values inline, and SKILL.md documents the
  contract.
- `cargo rustdoc` detection lints no longer run at deny level: a crate
  with broken intra-doc links exits non-zero under `-D`, which the runner
  classified as tool failure — the rustdoc detector reported reduced
  coverage (collapsing Test-health confidence) instead of the diagnostics
  it fully collected. The lints now run at warn level, preserving
  detection without breaking the exit contract.
- Scan denominators for `responsibility_cohesion`, `uncalled_functions`,
  the implicit-mixin coupling count and `single_use` counted eligible
  candidates instead of files checked, then went through zone adjustment
  that subtracts non-production file counts — collapsing the cohesion
  denominator to zero on real trees (degrading its score to a synthesized
  lower bound) and unit-mismatching the others. All four now count total
  files checked per the documented detector contract.
- Review-import provenance is now anchored rather than self-declared: an
  import payload's assessments and issues must be bound to the digests the
  scan that produced them recorded, so a hand-written or edited review file
  can no longer claim arbitrary provenance and overwrite scan findings.
- The plugin trust gate no longer hashes one copy of a file and executes
  another: the loader runs the same resolved path whose bytes were hashed,
  closing the check-then-exec window a concurrent write could exploit.
- Merge-link semantics for review imports now hold across payload order
  and repeated identical imports. A merged duplicate re-reported by a
  payload is decided against the post-batch state, so a primary returning
  later in the same payload no longer reopens its duplicate beside it;
  merge chains are followed through intermediates that were themselves
  merged, so successive merges keep the oldest duplicate merged into the
  surviving terminal primary; group membership now resolves through the
  whole connected merge group in both directions (duplicates' own
  attestations plus member lists), and state-owned merge metadata
  survives wholesale detail refreshes, so a refreshed primary's
  replaced detail and multi-branch merges still keep one open row per
  concept; and the stale-cleanup reconciliation
  reopens exactly one reported duplicate per closed merge group — its
  sibling resolves through the group's member list instead of
  reopening, and no merge attestation is ever rewritten, so identical
  re-imports and returning primaries keep one open row per merged
  concept.
- Holistic review imports now retain an exact `concern_verdict: "confirmed"`
  and create open `concerns::...` work items with the intended concern file,
  type, verdict, and stable identity instead of misrouting them to ordinary
  `review::...` items. Ordinary reviews, dismissed or positive observations,
  and per-file imports are unchanged; existing stored work items are not
  rewritten by this fix.
- Next.js directive parsing handles a UTF-8 BOM at the start of a source
  file, before client or server directives, including before leading comments.
  Sources are read as explicit UTF-8 rather than through the host locale, so
  this also works under Windows ANSI code pages. This prevents
  missing-directive false positives and silently missed server-only imports.
- Test-coverage false positives across five classes. Owner-boundary coverage
  now credits python split modules (`<owner>_*.py` siblings and package
  descendants) and C# owner-stem siblings exercised through a tested owner;
  TypeScript barrel resolution handles `export * as` and indented re-exports,
  follows barrel-to-barrel chains, and no longer credits re-exports inside
  block comments; literal-string dynamic imports (`importlib.import_module`,
  parametrize tables, module constants) count as direct coverage; the
  `over_mocked` test-quality verdict now requires a twofold mock surplus with
  thin per-test verification, so orchestration-heavy test files (monkeypatch
  seam wiring with real assertions) no longer flag.
- Python dynamic-import coverage no longer credits calls or parametrized test
  definitions in statically false literal `if` branches. Ordinary helper
  functions with no caller in the same file keep their bounded coverage
  credit, since a harness or external caller may invoke them.
- The `over_mocked` verdict additionally triggers on an absolute mock surplus
  (more than ten mocks per test function), so padding vacuous assertions can
  no longer mask excessive mocking. The threshold is calibrated so no
  previously silent test file newly flags.
- C# owner promotion now requires the tested owner's source to reference a
  helper sibling's type name; unreferenced stem-matching siblings stay
  coverage gaps, while partial owner parts still promote.
- Go dependency graphs resolve backquoted (raw-string) import paths, and
  `_test.go` edges no longer participate in cycle analysis, so external test
  packages sharing an import no longer report a false dependency cycle.
  Orphaned, coupling, and single-use results are unchanged.
- Python coverage mapping tightened three ways: dynamic-import names resolve
  only when every same-file binding agrees (a name rebound between uses no
  longer mints false credits); directory-bearing `.py` specs no longer fall
  back to bare-basename matching; relative imports (`from . import helper`)
  resolve against the importing test file's package.
- Security detectors no longer misattribute lines in files with multi-line
  block comments: comment stripping preserves line alignment, commented-out
  dangerous calls stay silent, and C++ raw strings / C# verbatim and
  interpolated strings are treated as literals. SQL-injection patterns match
  comment-free text, so commented-out query code no longer flags.
- C++ and C# insecure-random detection now matches security-context tokens as
  identifier subwords. Non-security variables such as `monkey` and `keyboard`
  no longer flag merely because their names contain `key`; underscore-combined
  contexts such as `api_key` and `secret_token`, camelCase forms such as
  `apiKey` and `authToken`, and acronym-prefixed forms such as
  `APIKey`, `JWTToken`, and `RSAKey`, standalone `token` contexts,
  and context-bearing comments remain detected.
- Plan clusters completed with resolved issues now reactivate when those
  issues reappear in a scan, restoring manual cluster membership and queue
  placement. Durable user dispositions (wontfix, permanent skips) still hold.
  Temporary skips (`deferred`) and triaged-out members now stay parked rather
  than reactivating a completed manual cluster; only genuinely open members
  reactivate it.
- Coverage hook contract: `parse_test_import_specs` now receives the test file
  path, enabling package-relative import resolution. Custom language plugins
  defining this hook must accept the new `test_path` argument.
- `plan.json.bak` keeps the document a multi-save command started from.
  Triage stage commands and mixed `plan resolve` batches save the plan more
  than once per invocation; only the first save now rotates the backup, so
  recovery no longer lands on an intermediate state.
- `plan scan-gate --skip` now waives the gate only for the current plan cycle.
  Starting a new cycle or refreshing its scan baseline clears the old waiver,
  so gated resolution requires a fresh scan or a new note-backed skip. Earlier
  skip and blocked-attempt notes remain in the execution log, and other
  workflow markers are unchanged.
- A disabled badge (`--no-badge`, `generate_scorecard: false`, or
  `AMUSSIS_NO_BADGE`) no longer errors on installs without Pillow when a
  badge path is also set: a cycle-8 regression gated the scorecard module
  import on Pillow presence, so the disabled evaluation never ran and the
  emit fell through to the missing-dependency error. The gate is reverted;
  all three disable routes skip uniformly in both install profiles.

### Added

- Deleted-file findings now resolve everywhere. Deletion evidence (the
  finding's source file no longer exists) outranks the suspect guard for open
  findings, so a detector that did not run in a scan — a skipped slow phase, a
  phase that crashed without a coverage record — can no longer leave a deleted
  file's finding open and unmarked. `amussis scan` additionally reconciles
  `state-<lang>.json` files whose language has no source files left under the
  scan path (after a merge and from the scan refusals), marking deleted-file
  findings `file_deleted` without fabricating scan metadata; queue references
  to them are superseded the same way a scan supersedes them. Import merges
  keep review records on their own disposition path, so an import never
  resolves user-held review work through this probe. Operator exclusions
  outrank that deletion evidence: a scan-time or attested exclusion stamps a
  mechanical record `scan_excluded`/`excluded` (strict still charges the
  un-attested kind) even when its detector did not run, and import-origin
  review records stay on the import door's disposition so a scan-time
  exclusion never auto-resolves user-held review work.

- Go dependency analysis: file-level dependency graphs built from `go.mod`
  module paths and intra-module import resolution (all files of an imported
  package count as importers), powering the `deps`, `cycles`, and `orphaned`
  detect commands, review setup, and visualization. Stdlib, cgo, and external
  imports are skipped; `_test.go` and `package main` files are build roots.
- Scans for 31 languages, with full-depth plugins for TypeScript, Python, C#,
  C++, Dart, GDScript, Go, and Rust, and linter-backed support for the rest.
- Mechanical scoring across file health, code quality, duplication, test
  health, and security, with per-detector potential, failures, and dimension
  weights.
- LLM-based subjective review across 20 dimensions, including elegance,
  contracts, type safety, abstraction fit, and design coherence, with packet
  preparation, batch runners, and import of external assessments.
- A persistent living plan in `.amussis/`: review, plan creation, triage
  stages, an ordered execution queue, clusters, skips, and reopen.
- Strict, lenient, objective, and scan-verified score channels, plus
  attestation-gated suppressions, exclusions, zone changes, and operator
  settings.
- Scorecard image generation, JSON output for status and queue surfaces, and a
  CI profile for full-codebase health gates.
- A documented CLI contract: stable exit codes, payload-only stdout, and
  diagnostics on stderr.
- Human reference documentation for the CLI, trust model, and CI usage, and a
  self-sufficient agent skill document (`docs/SKILL.md`) any harness can load
  directly.

### Removed

- The `setup` and `update-skill` commands, the 12 per-interface skill
  overlays (`docs/AMP.md` through `docs/WINDSURF.md`), and
  `reference/agents.md`. Agent harnesses load skills natively now, so
  `docs/SKILL.md` is the single skill document an agent consumes directly —
  read or copy it into the harness's skills directory; Amussis ships the
  document, not install machinery.
