# W7 Rust diagnostic identity — delivery report

Worktree `/home/viclatez/w7-rusttools`, branch `fix/rust-diagnostic-identity`.
Lens: `convoy-rustplugin.md` §§1–8, §12–§13 (+D-B). No commit (architect integrates).

## Outcome

done — all inventory items implemented; Sentinel route-by-run blocker fixed and
re-verified live; gates green; broad sweep completed: 11353 passed
(scorecard file excluded — documented pre-existing PIL/font failure).

## Per-finding evidence

### §2 [HIGH] Namespace partition + tier
- Mechanism: three parsers shared one unfiltered parser; one E0425 minted
  clippy+cargo+rustdoc items across two score dimensions; `cargo_error`
  phase tier 3 vs catalog tier 2.
- Fix: `tools_messages._parse_cargo_messages(code_filter=…)`: clippy phase
  `clippy::*` only, `parse_cargo_errors` rustc (non-clippy/non-rustdoc,
  warning+error), rustdoc phase `rustdoc::*` only (compiler errors drive
  `tool_failed`/attribution, mint no doc items). Codeless diagnostics drop
  from clippy/rustdoc filters — rustc parser is their single home (§2
  strict; rustdoc `tool_failed` comes from package_id attribution, not
  codeless items). Phase tier 3→2.
- Pins: `test_namespace_partition_one_error_one_detector`,
  `test_cargo_error_tier_matches_registry_meta`,
  `test_codeless_partition_single_home_rustc` (codeless warn+error →
  cargo only; pre-fix clippy=1/cargo=1/rustdoc-error=1 reproduced live).

### §1 [HIGH] Stable per-diagnostic ids (shared factory)
- Fix: rust parser mints `{code}@{line}:{column}` (+digest when column
  absent); shared `tool_factories.tool_entry_name` fallback
  `{smell}::{line}[:{col}]::{digest}` for go/cxx/kotlin consumers;
  `_issue_name` delegates to it. Per-code `detail.kind` for rustc.
- Pins: `test_same_line_diagnostics_get_distinct_entry_ids`,
  `test_clippy_phase_same_line_entries_get_distinct_ids`; pre-fix 3→1 id
  reproduced. Go/cxx/kotlin suites green (see gates).

### §3 + D-B [HIGH] De-force groups; `clippy_pedantic` backlog
- Scored `CLIPPY_WARNING_CMD` carries no forced flags (matches project's
  own `cargo clippy`; bractea `multiple_crate_versions="allow"` nullified
  by `-W clippy::cargo` field-confirmed — scored path now preserves it).
- Backlog `CLIPPY_BACKLOG_CMD` = `-A clippy::all` + forced
  pedantic/cargo/restriction groups (Sentinel fix: routes by run, keeps
  every `clippy::*` emitted; default-warn silenced by `-A`, so no
  double-filing). New tier-4 zero-weight detector `clippy_pedantic`:
  catalog meta + DISPLAY_ORDER + `SCORING_EXCLUDED_DETECTORS` (true zero
  weight — tier alone does not exclude), phase publishes no potential.
- Live pin: `test_backlog_keeps_pedantic_doc_markdown_and_scored_respects_allow`
  — backlog kinds include `doc_markdown`/`unwrap_used`; scored codes
  exclude `doc_markdown`/`multiple_crate_versions`/`unwrap_used` under
  `[lints.clippy]` allows. Pre-fix backlog kept only `cargo_common_metadata`.

### §4 Restriction exemptions
- Exempt in every non-PRODUCTION zone (benches/examples/fuzz/script);
  `todo`/`unimplemented` added to exempt set; `#[cfg(test)] fn` helpers
  skipped via extended `tools_cfg_parser` (fn body-brace finder).
- Pins: `test_restriction_lints_exempt_in_non_production_zones`,
  `test_cfg_test_fn_helper_inline_skip` (pre-fix benches panic + cfg-fn
  unwrap both reported).

### §5 Dedup/span robustness
- Dedup key = structured `(file,line,col,code,message.message)`;
  `isinstance` guard on `code` (bare-string no longer nukes phase);
  spanless errors mint first manifest-attributed pseudo-entry;
  `_pick_primary_span`: usable primary preferred; primary marked-but-
  unusable rescues to first usable span; no primary marked → drop (§5.4/5.5).
- Pins: `test_bare_string_code_does_not_nuke_phase`,
  `test_dedup_keys_on_structured_fields_not_rendered_tail`,
  `test_secondary_only_span_is_not_filed_in_wrong_file` (secondary-only
  drops; empty-primary rescued — pre-fix pin asserted `[]`, corrected),
  `test_spanless_error_mints_manifest_pseudo_entry`.

### §6 Feature-union classification
- Second-chance default-features `cargo check` classifies (never
  suppresses): vanishing entries get `detail.feature_union_only`, tier 4.
  `--no-deps` asymmetry documented at `CARGO_ERROR_CMD`.
- Pin: `test_feature_union_only_entries_file_at_lower_tier`; live
  `--all-features` E0425=5 vs default=0 on mutually-exclusive fixture.

### §7 Rustdoc scope
- Nearest-manifest ownership in `_extract_workspace_rustdoc_packages`
  (inner scan no longer leaks outer package); explicit
  `AMUSSIS_RUST_TOOL_TIMEOUT` bounds consolidated budget;
  multi-failure attribution names all packages; entries filtered against
  the single scan-root join (no ancestor walk, no production assert).
- Pins: `test_rustdoc_nested_member_scan_does_not_leak_ancestor_package`,
  `test_rustdoc_multi_failure_names_all_packages`,
  `test_explicit_rust_tool_timeout_bounds_consolidated_rustdoc`.

### §8 Workspace facts
- Member scans retain `multiple_crate_versions` (member-manifest
  attribution); unknown-package metadata → root manifest (never emitting
  target); fact slug includes package (`bractea_config::field`);
  `wildcard_dependencies` joins structured dedup.
- Pins: `test_multiple_crate_versions_retained_on_member_scan`,
  `test_unknown_package_metadata_falls_back_to_root_manifest`.

### §2-scope No-manifest honesty
- `run_cargo_result` short-circuits to `tool_failed`
  ("no enclosing Cargo.toml…") instead of `--workspace` false-clean.
- Pin: `test_no_enclosing_manifest_is_reduced_coverage_not_clean`.

### §12/§13 Docs
- Rust README tool-backed-phases section rewritten (consolidated `cargo
  doc`, phase-budget env, partition, backlog `-A` semantics, metadata
  120s cap). CHANGELOG `[Unreleased] ### Fixed` entry added.

## Files touched
`tools.py`, `tools_messages.py`, `tools_cfg_parser.py`, `phases.py`,
`commands.py`, `__init__.py`, `README.md`,
`_framework/generic_parts/tool_factories.py`,
`base/registry/catalog_entries.py`, `base/registry/catalog_models.py`,
`engine/contracts/issues.py` (scoring-exclusion seam),
tests `test_tools.py`/`test_phases.py`/`test_scan_scope.py`, `CHANGELOG.md`.
Out-of-ownership note: registry/issues edits are the minimal D-B seam
(the alternative tier-only registration would still score).

## Gates
- `make lint typecheck arch ci-contracts` — green (re-run after Sentinel fixes).
- Scoped (completed, post-Sentinel-fix): rust + go + cxx +
  generic-plugin/exclusions/phase-builders/integrations/lang-discovery +
  next_lint + auto-cluster — 720 passed; scoring/detect suites — 215 passed.
  Earlier 1136-pass sweep included the documented pre-existing
  `test_scorecard` PIL/font failure (fails on main too, deselected-class).
- Broad `pytest -q amussis/tests/ --ignore=amussis/tests/scoring/test_scorecard.py`
  completed post-fix: 11353 passed, 20 skipped (194s). (An earlier `-x`
  run stopped at the since-fixed fixer pin at 6127 passed; uncapped runs
  timed out at 300s on this host.)
- Final-gate fixes (this round): §2 strict codeless partition (clippy/
  rustdoc drop `code==""`, rustc sole home); §5.5 span rescue (primary
  marked-but-unusable → first usable span; no-primary → drop); §7.4
  single scan-root join (ancestor walk + production assert removed).
  Pins corrected: clippy-noise + empty-primary asserted defective
  behavior; `test_codeless_partition_single_home_rustc` added; codeless
  fixtures in native-scope/refusal/scan-scope recoded to their homes.
- Sentinel fixes: detector-count pins 73/74→74/75 (reset 48→49) in
  `test_lang_discovery.py`; `_rule_of` strips the new digest segment and
  message-less entries gain no digest in `tool_factories.py` (the digest
  would otherwise break fixer resolution in production, not just tests).

## Deferred / rejected
- None dropped. Live dependents test repointed to backlog command
  (pre-fix pin asserted forced `unwrap_used` in scored flow — the
  defective behavior itself; updated and noted in-test).
- Existing exact-entry pins updated only for new `id`/`kind`/slug fields
  and the §2 partition (defective-behavior pins, called out per-test).
