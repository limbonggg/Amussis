# W2 packet — SARIF 2.1 export

Worktree /home/viclatez/w-w2, branch feat/2-autonomous. ABSOLUTE paths. Report to local/reports/w2-completion.md. NO PUSH.

## Why

Research Q4: SARIF 2.1 is the interop standard (TC charter widened 2025); no export blocks GitHub code-scanning integration. Amussis records are already SROS-shaped (provenance/HMAC/attestation/disposition) — map into SARIF properties.

## Design (architect-fixed)

- New command `amussis export --format sarif [--output FILE]` — add to registry (app/commands/registry.py), parser (follow an existing simple command's parser wiring), handler package `amussis/app/commands/export/`.
- SARIF 2.1.0 document: `$schema` (https://json.schemastore.org/sarif-2.1.0.json), `version: "2.1.0"`, `runs[0].tool.driver = {name: "Amussis", version: <tool version>, informationUri, rules: [...]}` — rules from the DETECTORS registry (id, name/short description; include only rules that appear in results OR all? → all catalog rules whose detector has ≥1 finding in state, plus a test for rule/result consistency).
- Results: one per open issue (status open; document the filter in help text). `ruleId` = detector, `level`: critical/high→error, medium→warning, low→note (map from tier/severity — inspect the issue model for the actual field), `message.text` = issue message, `locations[0].physicalLocation.artifactLocation.uri` = issue file (posix), `region.startLine` when detail carries line (omit region when absent — file-level findings are valid SARIF), `properties`: status, dimension (get_dimension_for_detector), confidence, tier, zone, provenance (mechanical vs review-origin), and `suppressed` handling: suppressed/excluded issues → omit by default (document).
- `--output FILE` convention: file is the artifact, stdout empty, existing file → UsageError (check how other commands implement this — copy the existing helper).
- `--format` default sarif (only format for now; unknown → UsageError).
- docs: reference/cli.md section (exit codes: 0 ok, 3 scan-required, 2 usage).
- Tests: command registered; SARIF structure (jsonschema-free structural asserts); rule ids match catalog; level mapping; file-level finding without region; open-only filter; --output file behavior; exit codes; determinism (two runs byte-identical).

## Acceptance

Gates: lint, typecheck, arch, filesize, commands suites, broad sweep (PIL exempt). Report with exact test names.
