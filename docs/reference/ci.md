# CI usage

Amussis works best in CI as a full-codebase health gate, not as a diff-only
linter. Run the CI profile against the same coherent project path you scan
locally.

## The CI profile

```bash
amussis scan --path . --profile ci --no-badge
amussis status --json
```

`--profile ci` skips slow and subjective phases, so a CI job can collect a
fresh mechanical snapshot without waiting for review work. A plain scan is
never gated on queue contents, under any profile. The three profiles are
`objective` (mechanical only), `full` (mechanical plus subjective review), and
`ci`. When `--profile` is omitted,
`scan` defaults to `objective`: mechanical findings are executable without
initial-review/workflow/triage placeholders (pass `--profile full` to include
subjective-review placeholders).

For incremental result updates after a full baseline scan, `amussis scan
--changed-since <git-ref>` analyzes the full project corpus (preserving
full-project denominators and unchanged findings), then upserts findings for
changed files and resolves findings for deleted or renamed-away files.
External linters still run project-wide. Pass `--coverage-report FILE` to
ingest LCOV (`lcov.info`) or Cobertura XML (`coverage.xml`) test coverage
reports alongside structural test-gap analysis.

`--no-badge` keeps the run from writing `scorecard.png`. Badge output is
controlled by:

| Control | Effect |
| --- | --- |
| `--no-badge` | Skip the scorecard for this run (also `AMUSSIS_NO_BADGE=true`) |
| `--badge-path PATH` | Write the scorecard to `PATH` instead of `scorecard.png` |
| `AMUSSIS_BADGE_PATH` | Environment default for the output path |

An explicit badge request that cannot be written fails the command; an implicit
request is skipped with a warning.

## Reading the result

`status --json` writes one JSON payload to stdout with `strict_score`,
`objective_score`, `overall_score`, `verified_strict_score`, `dimension_scores`,
`scan_coverage`, and `scan_metadata`. Diagnostics stay on stderr, so the payload
survives any `--log-level`. See
[Machine-readable output](cli.md#machine-readable-output) for the other JSON
surfaces, and [Exit codes](cli.md#exit-codes) for the codes a workflow should
branch on.

On constrained Java runners, the PMD detector defaults to `--threads 0` to
avoid worker-thread fanout. Set `AMUSSIS_PMD_THREADS` to a PMD thread value such
as `2` or `0.5C` for more throughput.

## Policy-as-code gating (`amussis gate`)

Use `amussis gate` after `amussis scan` to enforce explicit quality thresholds
in CI without parsing `status --json` by hand:

```bash
amussis gate --min-strict 85 --min-objective 80 --max-t1 0 --max-open 25 --json
```

`amussis gate` also loads a JSON policy file via an explicit `--policy FILE`
(`.amussis/gate.json` is never auto-loaded) and supports `--max-coverage-warnings`.
CLI flags override file values, and the command exits `0` when all checks pass
or `1` when any threshold fails.

## Reusable GitHub Action

Use the turnkey composite action `limbonggg/Amussis` pinned to a release commit SHA to set up Python,
install Amussis, run the scan, publish a job summary table, export SARIF 2.1.0
findings, and optionally gate on `min-strict-score`:

```yaml
name: Amussis Health

on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read
  security-events: write

jobs:
  amussis:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1

      - name: Run Amussis scan
        id: amussis
        uses: limbonggg/Amussis@<commit-sha> # replace with a release commit SHA
        with:
          path: .
          profile: ci
          min-strict-score: "80"
          sarif-output: amussis.sarif

      - name: Upload SARIF to GitHub Code Scanning
        if: ${{ !cancelled() && steps.amussis.outputs.sarif-file != '' }}
        uses: github/codeql-action/upload-sarif@819595899d1cfe1cc8699600736abce75d59edb3 # v4.39.6
        with:
          sarif_file: ${{ steps.amussis.outputs.sarif-file }}
```

The action exposes `strict-score`, `overall-score`, `objective-score`,
`open-issues`, and `sarif-file` outputs. Set `min-strict-score` to fail the job
when `strict_score` falls below a threshold (SARIF export and the step summary
still run before the gate fails), or leave it empty to report only. Additional
inputs: `python-version` (default `3.11`), `extras` (default `full`), and
`extra-args` (extra flags passed to `amussis scan`). For production workflows,
pin the action to a full 40-character commit SHA (e.g.
`limbonggg/Amussis@<commit-sha>`) rather than a mutable tag such as `@v0`.

## Minimal GitHub Actions job

The [README CI section](../../README.md#ci) carries the minimal workflow: it
installs with `pip install -e ".[full]"` inside a checkout, runs the CI profile,
and reads `status --json`. Copy that install line rather than a bare
`pip install -e .`; the `[full]` extra is what brings the tree-sitter grammars
and optional detector dependencies.

For a monorepo, run one job or matrix entry per project path instead of
scanning the workspace root. True incremental or diff-only scanning is not the
supported model yet; compare full-codebase results across runs or enforce a
project-level threshold.

## Related

- [CLI reference](cli.md) — commands, streams, exit codes.
- [Trust model](trust.md) — operator configuration and zones.
