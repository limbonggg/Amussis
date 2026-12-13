# Development notes

Contributor-facing documentation for working on Amussis itself. User-facing
documentation lives elsewhere: start at the root `README.md`, then `reference/`
(CLI, trust, CI, agents) and `docs/scoring.md`.

- `ARCHITECTURE.md` — import-boundary decision record: may package X import Y?
- `PACKAGE_INTERNALS.md` — package layout and module guide.
- `DEVELOPMENT_PHILOSOPHY.md` — agent-first design stance; read before proposing abstractions.
- `QUEUE_LIFECYCLE.md` — work-queue phase model.
- `ci_plan.md` — CI operating model and required checks.
- `typecheck-ratchet.md` — mypy allowlist ratchet: coverage floor, per-round error budgets, expansion procedure.
- `expected_skips.toml` — test-skip fixture consumed by CI (not prose).
- `release/RELEASE_NOTES_TEMPLATE.md` — release-notes template.
