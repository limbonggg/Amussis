# W2 completion — `amussis export --format sarif`

Worktree `/home/viclatez/w-w2`, branch `feat/2-autonomous`. No push, no PR.

## What shipped

New command `amussis export --format sarif [--output FILE] [--state FILE]`:

- `amussis/app/commands/export/__init__.py` — package-root `cmd_export` dispatch (same shape as `backlog`/`show`).
- `amussis/app/commands/export/cmd.py` — handler: format gate, scan-required gate (`require_issue_inventory`, exit 3), existing-`--output` refusal (exit 2, `plan` pattern), `safe_write_text` to file with empty stdout, else one document via `emit_document`.
- `amussis/app/commands/export/sarif.py` — pure SARIF 2.1.0 builder (no I/O): `$schema`, `version`, `runs[0].tool.driver` (`name`, `version` from package metadata, `informationUri`, rules), one result per open unsuppressed issue.
- `amussis/app/commands/registry.py` — `export` registered (handler total is now 20; it was 19 before this change — `AGENTS.md`'s "20-command" line was stale-ahead and is now accurate, no edit needed).
- `amussis/app/cli_support/parser_groups.py` — `_add_export_parser` (copy of the `backlog` wiring: `--state`, `--format {sarif}` default `sarif`, `--output FILE`, epilog documenting the open-only filter).
- `amussis/app/cli_support/parser.py` — parser import + registration + `integrate:` block in `USAGE_EXAMPLES`.
- `reference/cli.md` — command row + machine-output row (exit codes 0/2/3 per the shared taxonomy).
- `CHANGELOG.md` — `[Unreleased] / Added` entry.
- `amussis/tests/test_output_flag_contracts.py` — `("export",)` added to `OUTPUT_INVOCATIONS` (the inventory test requires every `--output` flag to be contract-covered; the empty-value guard in `cli.main` already covers export, and the new entry pins it).
- `pyproject.toml` — `amussis/app/commands/export/` added to the mypy `files` allowlist (see Gates).

## Mapping decisions

- **Filter:** open-only. `status` canonicalized via `canonical_issue_status(...) == Status.OPEN`; issues with `suppressed is True` omitted even when open. Documented in `--help` epilog and `reference/cli.md`.
- **Level from tier** (the persisted issue field is integer `tier`, `Tier` enum 1–4; there is no severity string): tier 4/3 → `error`, tier 2 → `warning`, tier 1 or unreadable → `note`.
- **Rules:** only detectors appearing in results, catalogued from live `DETECTORS` (`id`, `name`, `shortDescription` = display, `fullDescription`/`help` = guidance). A persisted detector missing from the registry gets a synthesized rule from its id, so rule/result consistency always holds. A blank/missing detector coerces to `"unknown"` (mirroring the schema normalizer) so `ruleId` always names a declared rule.
- **Location:** `artifactLocation.uri` = issue `file` with `\` → `/`; `region.startLine` from `detail.line` else first valid `detail.lines` entry via `coerce_line_numbers`; no valid line → no `region` key (file-level finding). Codebase-wide findings carry the scan-scope sentinel `file="."` (test-coverage tail rollup) and an empty `file` names no path: both omit `locations` entirely rather than emitting a junk URI consumers reject.
- **Properties:** `id`, `status`, `confidence`, `tier` (only when a real `int`, omitted otherwise), `provenance` (normalized work-item origin via `normalized_work_item_origin` — a review record missing the `origin` key still reports `review_import`), plus `dimension` (`get_dimension_for_detector(...).name`, omitted when the policy has none) and `zone` when present.
- **Message:** issue `summary`.
- **Determinism:** results sorted by (detector, file, id); rules sorted by detector id; serialization `json.dumps(..., indent=2) + "\n"`.
- **Tool version:** `importlib.metadata.version("amussis")`, fallback `"unknown"` (tested).

## Tests (`amussis/tests/commands/export/test_cmd_export.py`, 52 tests)

Fail-pre evidence: the module did not exist before this change (import error at collection); the inventory test `test_inventory_covers_every_output_flag` failed against the new parser until the `OUTPUT_INVOCATIONS` entry landed; the builder-edge tests below fail against the first committed builder (junk `"."` URI, unmatched blank `ruleId`, empty provenance) and pass after the fix.

- `TestSarifStructure`: `test_document_shell`, `test_result_shape_and_location`, `test_rule_catalogued_from_registry`, `test_every_result_rule_is_declared`, `test_codebase_wide_finding_has_no_junk_uri["."|""]`, `test_blank_detector_reads_as_unknown_rule[""|"   "|None]`, `test_empty_document_is_wellformed`.
- `TestLevelMapping`: `test_tier_to_level[4,3,2,1]`, `test_unreadable_tier_is_note[6 params]`, `test_security_tier4_result_is_error`.
- `TestRegionHandling`: `test_file_level_finding_omits_region`, `test_lines_list_first_valid_entry_wins`, `test_invalid_line_omits_region`, `test_windows_separator_normalized_to_posix_uri`.
- `TestProperties`: `test_properties_carry_record_fields`, `test_provenance_infers_review_origin_without_key`, `test_unreadable_tier_property_is_omitted`, `test_missing_dimension_and_zone_are_omitted`.
- `TestOpenOnlyFilter`: `test_non_open_issue_is_not_exportable[5 params]`, `test_open_issue_is_exportable`, `test_suppressed_open_issue_is_not_exportable`, `test_handler_drops_non_open_and_suppressed`.
- `TestCmdExport`: `test_command_registered`, `test_default_format_is_sarif`, `test_unknown_format_is_usage_error`, `test_no_scan_is_scan_required`, `test_stdout_carries_only_the_document`, `test_output_file_is_the_artifact_stdout_empty`, `test_existing_output_file_refused`, `test_unwritable_output_is_a_command_error`, `test_tool_version_fallback_is_unknown`, `test_two_runs_are_byte_identical`.
- `TestExportCli` (subprocess `python -m amussis` in tmp fixture): `test_export_to_stdout_exit_0`, `test_export_without_scan_exit_3`, `test_export_unknown_format_exit_2`, `test_export_output_file_stdout_empty`, `test_export_refuses_existing_output_exit_2`.

## Gates

- `make lint` — pass (`ruff check .`).
- `make arch` — pass (3 contracts kept).
- `make typecheck` — pass. Coverage note: the export package was initially absent from the mypy `files` allowlist in `pyproject.toml`, so the gate did not cover the new files; the follow-up commit allowlists `amussis/app/commands/export/` and the gate now covers 625 files (was 622) with the package clean.
- Arch ratchets (`test_arch_boundaries`, `test_facade_state_scoring`, `test_lifecycle_signals`, `test_typecheck_ratchet`, `test_filesize_ratchet`) — 55 passed.
- Commands suites (`test_cmd_export`, `test_output_flag_contracts`, `test_cli`, `test_parser_truth`, `test_direct_coverage_modules`) — pass.
- Broad sweep `pytest -q` over configured testpaths on the final committed tree (implementation restored, inventory fix and allowlist in place): **1 failed, 13590 passed, 20 skipped**. The sole failure is `test_scorecard.py::TestScorecardRendering::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card` — pre-existing environmental (PIL/font rendering), verified failing identically on the clean baseline tree with the implementation stashed. Exempt per packet ("broad sweep (PIL exempt)"). Baseline comparison: the same sweep on the bare baseline tree showed 2 failures (scorecard + the output-flag inventory test this change caused and fixed).

## Commits

Local commits on `feat/2-autonomous`: `e53f226 feat(cli): add amussis export --format sarif` plus one follow-up (builder validity edges, pinning tests, mypy allowlist, report corrections). No push.
