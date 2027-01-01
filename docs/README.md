# Amussis documentation

Start here for the documentation tree.

## User documentation

- [README](../README.md) — install, quick start, command overview, CI usage.
- [Skill](SKILL.md) — the harness-agnostic operating workflow for agents.
- [Scoring](scoring.md) — pools, dimensions, health score, and resolution kinds.
- [CLI reference](reference/cli.md) — commands, streams, exit codes, JSON output.
- [Trust model](reference/trust.md) — operator configuration, zones, plugins.
- [CI usage](reference/ci.md) — profiles, badge control, thresholds.
- [Stability preview](reference/stability.md) — current CLI, JSON, SDK and state schema surfaces (preview; no compatibility promise).

## Reference and contributor documentation

- [Reference index](reference/README.md) — public CLI, trust, CI and stability contracts.
- [Development index](development/README.md) — architecture, package internals, queue lifecycle, CI plan, release process, and typecheck ratchet.
- [Changelog](../CHANGELOG.md) — user-visible behavior changes.
- [Contributing](../CONTRIBUTING.md) — setup, gates, tests and pull requests.
- [Repository guidelines](../AGENTS.md) — instructions for coding assistants working on Amussis itself.

## Bundled runtime documents

Only [SKILL.md](SKILL.md) and [scoring.md](scoring.md) are copied into
`amussis/data/global/` by `make sync-docs` and shipped inside the package. Edit
those two files at their top-level `docs/` paths; never edit the bundled copies
directly. All other documentation in this tree is repository-only.
