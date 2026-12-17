# CI usage

Amussis works best in CI as a full-codebase health gate, not as a diff-only
linter. Install a pinned Amussis in its own environment, scan the coherent
project path with the CI profile, then run `amussis check` as the failing gate.

## Install Amussis in its own environment

There is no package-index release yet. The checkout your job runs in is the
consumer project; `pip install -e ".[full]"` there installs the consumer
project (or fails), not Amussis. `pip install -e ".[full]"` is only for
developing Amussis inside its own checkout.

Install Amussis into an isolated venv from a full 40-character commit SHA (or
a hash-locked artifact from your internal index); branch and tag refs are
mutable:

```bash
python -m venv "$RUNNER_TEMP/amussis-venv"
"$RUNNER_TEMP/amussis-venv/bin/python" -m pip install \
  "amussis[full] @ git+https://github.com/limbonggg/Amussis.git@<full-40-char-commit-sha>"
```

The `[full]` extra brings the tree-sitter grammars and optional detector and
reporter dependencies; a bare source install runs degraded. Use the venv's
`bin/amussis` (or activate the venv) for the scan and gate steps.

## The CI profile

```bash
amussis scan --path . --profile ci --no-badge
amussis check --policy mechanical-only
```

The three scan profiles are `objective` (mechanical only), `full` (mechanically
the same scan plus subjective-review placeholder requests; it does not run a
review itself), and `ci` (objective presentation with slow phases disabled).
Every shipped language plugin defaults to `objective` when `--profile` is
omitted. Integration depth is separate from the scan-profile default: C# and
C++ have full-depth detector integrations even though they also default to
`objective`.

`--profile ci` is not a gate bypass: plain scans are never gated on queue
contents, because there is no mid-cycle scan queue gate. A scan that runs
exits `0` regardless of findings; exit `3` from `scan` means no supported code
under the scan path (or another workflow/safety gate), not "issues found".
`--force-rescan` remains an attested cycle reset requiring a non-empty
`--attest` under every profile.

## Certification gate

`status --json` is a report, not a threshold gate: it exits `0` even below
target. `amussis check` is the failing gate:

- exit `0` — the target is met and certification passes under the active policy;
- exit `3` — certification is unmet; the blockers and their remedies are listed
  on stdout (or the blockers are carried in the JSON document);
- exit `2` — bad invocation (for example an invalid `--policy` value).

The active policy comes from `--policy certified|mechanical-only`, otherwise
from the operator-scoped `certification_policy` configuration key (default
`certified`; set it with
`amussis config set certification_policy mechanical-only --attest "..."` on the
operator's own config). Under `certified`, mechanical and subjective evidence
must be complete, verified, and meet the target; `operator_attested_unverified`
and `self_declared` review evidence is not certified review provenance. Under
`mechanical-only`, subjective blockers move to `certification.advisory`, the
result is labeled `mechanical-only`, and it is never reported as `certified`.
The `certified` policy additionally requires the work queue to be drained;
open work items are reported as `queue_not_drained`. `mechanical-only` does
not require a drained queue.
A CI job that only runs a mechanical scan should pass `--policy mechanical-only`
or configure that policy; the default `certified` policy fails until verified
review evidence is imported. Both examples on this page pass the flag.

Stored scores are never authority. `check` recomputes detection evidence before
deciding certification, so editing stored scores in `.amussis/state.json`
cannot turn an unmet gate into a pass. `check --format terminal|json` (or
`--json`) and `--state FILE` follow the same machine-output and state rules as
other commands.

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
`scan_coverage`, `scan_metadata`, `strict_target`, and `certification`.
Diagnostics stay on stderr, so the payload survives any `--log-level`.
`strict_target` keeps `target`, `current`, `gap`, `state`, and `warning`, and
adds `met`, `certified`, `policy`, and `blockers`; `certification` carries the
same policy verdict and blocker/advisory detail. `check --json` emits the same
`strict_target` and `certification` data as its check document.
`status --by-language --json` adds `languages` and `aggregate`, with top-level
`strict_target`/`certification` evaluated from the whole-document aggregate. See
[Machine-readable output](cli.md#machine-readable-output) for the other JSON
surfaces, and [Exit codes](cli.md#exit-codes) for the codes a workflow should
branch on.

On constrained Java runners, the PMD detector defaults to `--threads 0` to
avoid worker-thread fanout. Set `AMUSSIS_PMD_THREADS` to a PMD thread value such
as `2` or `0.5C` for more throughput.

## Minimal GitHub Actions job

Pin third-party actions by full commit SHA and grant only read permission for
the checkout; the job needs no write token. Replace `AMUSSIS_COMMIT` with the
full commit SHA you reviewed.

```yaml
permissions:
  contents: read

jobs:
  health:
    runs-on: ubuntu-latest
    timeout-minutes: 15
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - uses: actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0
        with:
          python-version: "3.11"
      - name: Install pinned Amussis in an isolated venv
        env:
          AMUSSIS_COMMIT: "1e81b72fa7f57d2627d8efa9140e7a9128cbd475" # full 40-char SHA
        run: |
          python -m venv "$RUNNER_TEMP/amussis-venv"
          "$RUNNER_TEMP/amussis-venv/bin/python" -m pip install \
            "amussis[full] @ git+https://github.com/limbonggg/Amussis.git@${AMUSSIS_COMMIT}"
      - run: "$RUNNER_TEMP/amussis-venv/bin/amussis scan --path . --profile ci --no-badge"
      - run: "$RUNNER_TEMP/amussis-venv/bin/amussis check --policy mechanical-only"
```

The [README CI section](../README.md#ci) carries the complete trigger block.

## Monorepos and polyglot projects

For unrelated projects in a monorepo, run one job or matrix entry per coherent
project path, from inside that project directory (or with
`AMUSSIS_ROOT=<project>`). State is project-root scoped, not `--path` scoped:
pointing `--path` at a sibling project without changing the root scans that
path into the wrong `.amussis/state.json`.

For one coherent multi-language project, scan every language into the single
project state document and inspect the per-language view:

```bash
amussis scan --by-language --profile ci --no-badge
amussis status --by-language --json
```

`--by-language` refuses `--lang` and `--state` (it covers every detected
language in the one project state file), and a scan with no detected languages
exits `3`. True incremental or diff-only scanning is not the supported model
yet; compare full-codebase results across runs and gate on `amussis check`.

## Related

- [CLI reference](cli.md) — commands, streams, exit codes.
- [Trust model](trust.md) — operator configuration and zones.
