# Development notes

Contributor-facing documentation for working on Amussis itself. User-facing
documentation starts at the [documentation index](../README.md); the public
contracts live under [reference](../reference/README.md), and the runtime skill
documents are [SKILL.md](../SKILL.md) and [scoring.md](../scoring.md).

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — import-boundary decision record: may package X import Y?
- [`PACKAGE_INTERNALS.md`](PACKAGE_INTERNALS.md) — package layout and module guide.
- [`DEVELOPMENT_PHILOSOPHY.md`](DEVELOPMENT_PHILOSOPHY.md) — agent-first design stance; read before proposing abstractions.
- [`QUEUE_LIFECYCLE.md`](QUEUE_LIFECYCLE.md) — work-queue phase model.
- [`ci_plan.md`](ci_plan.md) — CI operating model and required checks.
- [`typecheck-ratchet.md`](typecheck-ratchet.md) — mypy allowlist ratchet: coverage floor, incremental error budgets, expansion procedure.
- [`release/RELEASE_NOTES_TEMPLATE.md`](release/RELEASE_NOTES_TEMPLATE.md) — release-notes template.
- [`release/PUBLISHING.md`](release/PUBLISHING.md) — tag and GitHub release process.
- [`release/EXTERNAL-CYCLE-EVIDENCE.md`](release/EXTERNAL-CYCLE-EVIDENCE.md) — external-cycle release criteria and evidence.

CI fixtures live with the rest of the repository tooling, not in the
documentation tree: [`tools/ci/expected_skips.toml`](../../tools/ci/expected_skips.toml)
and [`tools/ci/collection_baseline.toml`](../../tools/ci/collection_baseline.toml).

See also [contributing](../../CONTRIBUTING.md) for the local and dev-container
setup, [repository guidelines](../../AGENTS.md), and the
[changelog](../../CHANGELOG.md).
