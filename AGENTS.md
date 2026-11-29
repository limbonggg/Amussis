# AGENTS.md

Instructions for coding agents working on Amussis itself. For using Amussis on
another codebase, read the root [README](README.md) and install the bundled
skill with `amussis update-skill <interface>`.

## Setup

Python 3.11+ and `make`. Create and activate a virtualenv first; the Makefile
prepends `.venv/bin` to `PATH` on POSIX and `.venv/Scripts` on Windows.

```bash
python -m venv .venv
. .venv/bin/activate
make setup
```

`make setup` installs the base package editable, the CI tools, and the git
hooks. For optional dependencies (tree-sitter grammars, scorecard), run
`make install-full-tools` after activating the virtualenv.

## Checks

Run the narrow gate for the area you changed, then `make ci-fast` before you
call the work done.

```bash
make lint          # ruff
make typecheck     # mypy
make arch          # import-linter contracts
make ci-contracts  # CI/workflow contract tests
make tests         # pytest over the configured testpaths
make ci-fast       # lint + typecheck + arch + ci-contracts + tests
```

Additional gates: `make tests-full` (the suite as run in the full-extras CI
job), `make package-smoke` (build and install the wheel), and `make scan-blobs`
(binary/blob check). CI runs every one of these gates, plus a Windows test job.

## Layout

- `amussis/app/` — CLI layer: parsers, one package per command, output.
- `amussis/base/` — foundational infrastructure: config, discovery, registry.
- `amussis/engine/` — scan, scoring, plan, and work-queue internals.
- `amussis/intelligence/` — review, narrative, and analysis.
- `amussis/languages/` — language plugins and their detector data.
- `amussis/tests/` and `amussis/languages/*/tests/` — tests.
- `dev/ARCHITECTURE.md` — import-boundary decision record.
- `dev/PACKAGE_INTERNALS.md` — package layout and module guide.
- `dev/QUEUE_LIFECYCLE.md` — the work-queue phase model.
- `dev/ci_plan.md` — CI operating model and required checks.

Read `dev/DEVELOPMENT_PHILOSOPHY.md` before proposing a new abstraction or a
compatibility shim.

## Documentation

- Edit the hand-authored sources in `docs/`. Do not edit
  `amussis/data/global/*.md`; those are bundled copies.
- Run `make sync-docs` after changing `docs/*.md`. The bundled-sync test fails
  if the copies drift.
- Human reference pages live in `reference/`. Contributor notes live in `dev/`.

## State and fixtures

- `.amussis/` is local scan state. Do not commit it.
- Do not run `amussis scan` against the repository root in a check; it writes
  `.amussis/`. Use a temporary fixture with `--path`.
- Tests that need a project build one under `tmp_path`; do not point them at
  the checkout.

## Commits

Use conventional subjects: `fix: ...`, `feat(scope): ...`, `docs: ...`,
`chore: ...`. Keep each commit to one logical change.
