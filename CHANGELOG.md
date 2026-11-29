# Changelog

All notable changes to Amussis are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Sub-path scans disclose how many external test files were considered for
  static coverage mapping, persist the count in scan coverage state and
  `query.json`, and document that the scan never executes tests.

### Changed

- Zone overrides are scoped to the project root that recorded them, so setting
  or clearing a path in one repository no longer changes another repository's
  zone or score. Legacy flat entries remain global until explicitly adopted or
  removed per file, and `config unset zone_overrides` now refuses a cross-project
  wipe.
- Agent skill content updated (skill v21): the review workflow teaches the
  durable dry-run → subagent results → import-run flow with attested
  commands, replacing removed `--prepare`/merge flows; manual overrides are
  documented as provisional until the next scan.

### Fixed

- Review imports no longer advance the scan ledger. Importing review results
  leaves the scan count, last-scan timestamp, tool metadata, and scan history
  unchanged, so status, score trends, and scan-count-keyed workflow describe
  real scans only.
- `--scan-after-import` records nothing when the follow-up scan is deferred
  by unfinished queue work, and exactly one history row when that scan
  actually runs.
- Work phases now serve exactly the queue's entries: queued synthetic review
  units and imported review findings are executable instead of hidden, and a
  queued subjective assessment survives mid-cycle imports.
- Review imports no longer delete open mechanical work from the queue, they
  re-queue reopened or undispositioned findings, and they keep skipped
  findings out of `queue_order`.
- A dimension already covered by open review findings is represented by those
  findings rather than a duplicate assessment placeholder.
- Triage no longer hides queued objective work unless the current triage is
  pending; a stale or re-queued triage cannot silently strand queued items.
- A pruned subjective cluster now renders the count of its shrunken
  membership instead of the original member count.
- `plan` renders its User-Ordered Queue honestly: the header counts only
  rendered items, and any queued ID the execution queue cannot serve is named
  in a disclosure note instead of being silently dropped from the body.
- `plan` without a living plan now includes the backlog section, so unassessed
  review requests are no longer invisible on every plan surface.
- `plan --help` no longer claims a "full" markdown; it discloses the queue's
  selection rule.
- `amussis plan` no longer prints a row under both Open Items and Backlog when
  the living plan has no live queue work (for example after skipping the last
  queued item); the Backlog section omits work the execution sections already
  render, while the User-Ordered Queue's priority view is unchanged.
- `show subjective` renders real open subjective work (assessment requests
  plus review findings matched by canonical dimension key) instead of "No
  open issues matching: subjective"; `show --chronic` with no reopeners
  prints an honest empty state instead of a `<chronic>` token.
- Review-import pruning refreshes engine-generated cluster descriptions on
  both prune paths while never rewriting user-authored text.
- Aggregated Elegance scorecard rows disclose their component count through
  the real projection; review-quality summaries label batch means and totals.
- Bandit partial results no longer claim "checks were skipped" when findings
  were imported; skips are only reported on total failure.
- The score-freeze reminder no longer contradicts import-time score movement.
- Help and hint text matches the commands it describes: the `show --help`
  example runs as printed, the review `--prepare` summary names the real
  subagent run directory, and the triage-start attestation floor equals the
  enforced gate (80 chars, one constant for hint and check).
- Scan output no longer promises objective work that `amussis next` does not
  serve: the top action and workflow nudge name the queue's actually-served
  head (for example the initial subjective review on a fresh scan).
- `AMUSSIS_BADGE_PATH` now moves badge output as documented. The badge path
  resolves CLI flag, then an explicitly configured path, then the environment
  variable, so a schema-default fill can no longer shadow the operator's
  environment choice.
- The exit-code table no longer advertises `127` as a CLI code. It is the
  review runner's per-batch launch-failure sentinel, converted to exit `1`
  before the process exits.
- `config migrate --help` now lists every refused operator-scope key instead
  of a five-key subset that could drift from policy.
- The duplicate-code log line now names both the small-block suppression rule
  and the near-pass size gate, matching the detector's real thresholds.
- `make install-hooks` and `make setup` resolve the shared hooks directory,
  so they work from a linked git worktree as well as the main checkout.
- Review follow-ups name remedies that exist: environment badge controls
  instead of unparsed flags, and a `--run-batches` rerun that actually
  imports and scans instead of a `--prepare` pairing that cannot.
- Python scans no longer treat an unavailable unused-import linter or a refused
  supplemental ruff smell run as a clean detector. Refusals publish reduced
  coverage with remediation, omit an unmeasured denominator, and cannot
  auto-resolve or verify findings by absence.
- Machine-readable scan coverage now publishes one warning per reduced detector,
  identical to its canonical `scan_coverage.detectors` record. Repeated losses
  for one detector merge into a single warning and full detectors emit none, so
  `scan_coverage.warnings` no longer reports missing, duplicate, or stale gaps.
  No scoring weight, formula, or confidence policy changed; preventing a prior
  false auto-resolution can correctly leave that finding open.
- Coverage gaps no longer disappear between scan and status. A crashed phase
  records reduced coverage under its registered detector ids instead of its
  display label, an unavailable jscpd run records reduced
  `boilerplate_duplication` with no potential, and `status` re-emits the
  persisted `scan_coverage`/`score_confidence` in its `query.json` and both
  `--json` forms and prints a reduced-coverage caveat. Third-party phases that
  declare no ids keep the legacy label fallback.
- First-scan narrative headlines count only scored dimensions that actually
  contain open issues, instead of the three lowest-scoring dimensions (normally
  unassessed subjective placeholders), and use honest zero- and
  one-dimension wording.
- `backlog --format json` now answers refusals with the canonical machine error
  document on stdout and the remedy on stderr, including refusals raised before
  command dispatch. Terminal and Markdown output are unchanged.
- Python `detect unused --json` now reports project-relative file paths like the
  human and TypeScript channels, without mutating detector-owned entries or
  changing detector internals.
- `show --code` and `next` issue previews now refuse persisted paths that
  resolve outside the active project, including `..` escapes, absolute host
  paths, and escaping in-project symlinks. In-project snippets and the generic
  absolute-path snippet helper keep their existing contracts.
- Python's pyflakes fallback now parses real diagnostic locations across
  legacy and current output formats, preserving the file, line, and column so
  findings cannot persist against a nonexistent `file:line` path or bypass
  `__init__.py` re-export suppression.
- `next --format json` and `status --json` now answer refusals raised before
  command dispatch with exactly one canonical error document on stdout and
  prose on stderr. Handler self-emission and terminal/Markdown output are
  unchanged.
- `show --code`, `next`, and plan cluster member display no longer crash on a
  persisted scalar, boolean, or object `detail.lines`; one strict coercion now
  reads line coordinates, so a scalar positive integer is one line, invalid
  entries are dropped, and valid output keeps its five- and eight-line caps.


## [0.1.1] - 2026-11-27

### Changed

- Reset Amussis to an independent 0.1.1 release line and adopted the MIT
  license.
- Removed inherited release history and upstream attribution; authorship is
  recorded as Amussis contributors.
