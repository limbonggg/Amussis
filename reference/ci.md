# CI usage

Amussis works best in CI as a full-codebase health gate, not as a diff-only
linter. Run the CI profile against the same coherent project path you scan
locally.

## The CI profile

```bash
amussis scan --path . --profile ci --no-badge
amussis status --json
```

`--profile ci` skips slow and subjective phases and bypasses the mid-cycle scan
queue gate, so a CI job can collect a fresh mechanical snapshot without waiting
for review work. The three profiles are `objective` (mechanical only), `full`
(mechanical plus subjective review), and `ci`. When `--profile` is omitted each
language plugin supplies its default: `full` for Python, Rust, TypeScript, Go,
Dart, and GDScript; `objective` for the generic plugins and for C# and C++.

Integration depth is separate from the scan-profile default: C# and C++ have
full-depth detector integrations, although they still select `objective`
unless a profile is explicitly requested.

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

## Minimal GitHub Actions job

The [README CI section](../README.md#ci) carries the minimal workflow: it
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
