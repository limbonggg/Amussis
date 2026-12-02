# Trust model

Amussis scans code it did not write, including `.amussis/config.json` from the
repository under scan. That file is **input**, not authority. Eleven settings
decide what the tool *does* rather than what it *reports*, so they are read
from the operator's own configuration and never from the scanned repository:

| Key | Why it is operator-scoped |
| --- | --- |
| `trust_plugins` | Authorises executing `./.amussis/plugins/*.py` — code from the repo |
| `trusted_plugins` | The path-to-sha256 pin map that grant is checked against |
| `exclude` | Decides which files are invisible to every detector |
| `target_strict_score` | Decides whether a run passes |
| `badge_path` | Decides where a file gets written |
| `ignore` / `ignore_metadata` | Decide which findings leave a scoring channel |
| `zone_overrides` | Decides which detectors run for a path and which findings leave the score; each entry is scoped to the project root that recorded it |
| `bandit_skip_tests` | Suppresses security findings without ever reporting them |
| `large_files_threshold` | Decides whether a large-file finding is produced at all |
| `props_threshold` | Decides whether a bloated-interface finding is produced at all |

If a scanned repository sets any of them, they are ignored with a warning
naming the file and the keys.

## Where the operator configuration lives

The operator configuration lives outside the project — `%APPDATA%\amussis\config.json`
on Windows, `~/.config/amussis/config.json` elsewhere. `AMUSSIS_OPERATOR_CONFIG`
overrides the location. The file must stay outside the scanned tree: a file the
repository can write carries the repository's decisions, so Amussis refuses to
treat one as authority for code execution, exclusions, or the pass mark.

## Viewing a repository's attempts

`amussis config migrate --operator-scope` reports the keys a project file tries
to set; it does not accept them:

```bash
amussis config migrate --operator-scope         # report
amussis config migrate --operator-scope --yes   # report, and rewrite the project file
```

It refuses every one of those keys. Migration is a bulk copy of values the
repository chose, and you cannot attest to something you have not reviewed —
copying them would make the repository's decision a global one under your own
signature, with no attestation and no audit entry. Nothing reaches the operator
configuration from here, and each value stays in the project file as the record
of the attempt. `--yes` only controls whether that file is rewritten in place
(formatting normalised; no key is deleted), so without it the file is not
touched at all.

## Accepting a setting deliberately

After reviewing the repository, set the value yourself. The refusal prints the
same route for each key it names:

```bash
amussis plugins trust .amussis/plugins/foo.py      # trust_plugins, trusted_plugins
amussis suppress 'legacy/**' --attest "..."        # ignore, ignore_metadata
amussis exclude 'vendor/**' --attest "..."         # exclude
amussis zone set src/gen/models.py generated --attest "..."  # zone_overrides
amussis config set target_strict_score 95 --attest "..."
amussis config set badge_path svg/badge.svg --attest "..."
amussis config set bandit_skip_tests B104 --attest "..."
amussis config set large_files_threshold 1200 --attest "..."
amussis config set props_threshold 20 --attest "..."
```

Except for `plugins trust` — which records a sha256 pin, not an attested choice
— every route above takes the same anti-gaming attestation `suppress` does: it
must include `not gaming` and either `i have actually` or `reviewed`, it is
recorded in the state's `attestation_log`, and it marks the project
`needs_rescan`. A scope change makes every score already on disk stale.
`config set` refuses the keys whose value only a dedicated command can write
honestly (`ignore`, `ignore_metadata`, `zone_overrides`), so the route listed
for them is the command, never the generic setter.

In the commands above, `--attest "..."` stands for the full anti-gaming
sentence: it must include `not gaming` and either `i have actually` or
`reviewed`, and it should describe the review you performed.

## Zones

Zone overrides are operator-scoped but project-scoped in value. `amussis zone
set` records the current project's resolved root alongside each project-relative
path, so the same path in another repository is unaffected. Older flat entries
remain global and are labelled as such; move one deliberately with `amussis zone
adopt <file>` in its project, or remove one global entry with `amussis zone
clear --global <file>`. A moved or cloned checkout has a new project identity,
so re-run `zone set` there.

A zone value that removes findings from any detector or excludes the file from
scoring (`config`, `generated`, `script`, `test`, `vendor`) requires `--attest`.

## Plugins

Plugins are arbitrary Python from the scanned repository, so they only load when
the operator says so, by one of:

```bash
amussis --trust-plugins scan            # this run only
export AMUSSIS_TRUST_PLUGINS=1          # this shell only
amussis plugins trust .amussis/plugins  # approve these exact files
amussis plugins list                    # what is approved, and its status
amussis plugins untrust .amussis/plugins # revoke
```

Approval is per file and pinned by sha256, not by approving the directory's
future contents. A directory argument expands to the plugin files currently
present, each receiving its own pin; a newly added or changed file needs its
own approval. `untrust` accepts the same file-or-directory argument to remove
matching pins.

A directory-wide "yes" would mean "whatever bytes are here later," while the
repository controls those bytes: approve a helper today and a later commit
could otherwise swap it for something else that inherits the approval.
`plugins list` marks a pin as `CHANGED` when the file no longer matches, and a
changed file is skipped until you approve it again.

Trust is decided on resolved paths, so a symlink cannot redirect execution to a
file you never approved. When in doubt the answer is no: an unapproved plugin is
skipped with a warning naming the exact `plugins trust` command, never loaded
quietly.

## Related

- [CLI reference](cli.md) — streams, exit codes, JSON output.
- [CI usage](ci.md) — profiles and badge control.
- [Scoring](../docs/scoring.md) — how the strict score treats wontfix and
  resolved findings.
