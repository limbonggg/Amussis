# Contributing to Amussis

Amussis scans a codebase, scores its health, and drives an agent through a
prioritized fix loop. Contributions are welcome: bug reports, detector
improvements, tests, and documentation.

## Before you start

- Python 3.11 or newer (`requires-python` in `pyproject.toml`).
- For a large behavioural change, a new detector, or a scoring change, open an
  issue first so the design is agreed before the diff exists.
- Security problems: follow [SECURITY.md](SECURITY.md). It states what the
  repository gates, what a report must contain, and the current reporting
  channel (a public issue with an exploitable problem named in the title).
- [dev/DEVELOPMENT_PHILOSOPHY.md](dev/DEVELOPMENT_PHILOSOPHY.md) explains the
  agent-first design and the project's stance on compatibility shims. Read it
  before proposing a new abstraction.

## Set up

```bash
git clone https://github.com/limbonggg/Amussis.git
cd Amussis
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
make setup                    # editable install, dev tools, git hooks
pip install -e ".[full]"      # optional extras, so the full suite can run
```

CI installs the same toolchain from `requirements/ci.txt` and constrains the
extras with `-c requirements/ci.txt`. A failure that reproduces only in CI is
usually a tool-version or missing-extras difference, not a test that is wrong.

CI runs the suite on Windows without `make`. The equivalent setup there is:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements/ci.txt
python -m pip install -e ".[full]" -c requirements/ci.txt
python -m pytest -q
```

## Gates

Every gate runs locally and as a job in `.github/workflows/ci.yml`:

| Command | Checks |
| --- | --- |
| `make lint` | `ruff check .` |
| `make typecheck` | `mypy` over the tree |
| `make arch` | Import contracts in `.github/importlinter.ini` (the engine and intelligence layers must not import the app layer or tests) |
| `make ci-contracts` | Workflow/document contract tests and one lifecycle test |
| `make tests` | The test suite (`pytest -q`) |
| `make scan-blobs` | The binary gate: rejects binaries, archives and encoded payloads |
| `make package-smoke` | Builds a wheel, runs `twine check`, installs it into a throwaway venv and verifies the bundled docs match `docs/` (POSIX only) |
| `make ci-fast` | `lint`, `typecheck`, `arch`, `ci-contracts`, `tests` |
| `make ci` | `ci-fast`, the suite again, and `package-smoke` |

Run `make ci` before pushing. If a gate cannot run on your machine, say which
one in the pull request instead of leaving it unmentioned. The gate targets do
not install the dev toolchain: run `make setup` once, or they stop with
`CI tools missing`.

Wall-clock budgets (`make arch-timing`) run on a schedule, not as a merge gate:
a slow shared runner is not a defect in the tree.

## Git hooks

`make setup` (or `make install-hooks`) installs two hooks from `.githooks/`:

- `pre-commit` syncs `docs/*.md` into `amussis/data/global/` when documentation
  is staged, then runs the blob gate over the staged files.
- `commit-msg` rejects internal-development references (wave numbers, harness
  URIs). Commit history is user-facing: describe the change, not the process
  that produced it. Existing subjects use `fix:`, `feat(scope):`, `docs:` and
  `chore:`; follow that shape.

If you cannot install the hooks, the blob gate still runs in CI (`make
scan-blobs`), but the commit-message check does not: run
`python3 .github/scripts/check_commit_msg.py <message-file>` yourself, or keep
the hook enabled.

## Documentation

`docs/*.md` is the source. `amussis/data/global/*.md` holds the copies bundled
into the package; `make sync-docs` regenerates them, and the pre-commit hook
does it automatically when `docs/` is staged. Edit `docs/`, never the bundled
copies. `make package-smoke` fails if the two sets differ.

`README.md` and `CHANGELOG.md` live at the root. Reference material that the CLI
prints as bundled documentation belongs in `docs/`.

## Tests

Add the regression test next to the existing tests for the area you changed
(`amussis/tests/` mirrors the package layout). A test that pins a bug should
fail before the fix and pass after it.

CI compares each test report against `dev/expected_skips.toml`. A new skip that
no manifest entry covers fails the job, and an entry whose condition no longer
holds is reported as stale. Do not broadly skip tests to get a run green.

## Changelog

User-visible changes need a bullet under `## [Unreleased]` in
[CHANGELOG.md](CHANGELOG.md), in the matching `Added`, `Changed`, `Fixed`, or
`Removed` section. The file follows [Keep a
Changelog](https://keepachangelog.com/en/1.1.0/).

## Pull requests

- Branch from `main` and keep one logical change per pull request.
- Fill in `.github/PULL_REQUEST_TEMPLATE.md`; list the gates you ran.
- CI must pass. Review and merge settings live in the repository settings, not
  in this tree, so a green local run is necessary but not sufficient.
- Do not add binaries or archives. If one is genuinely required, it has to be
  registered with its sha256 in `.github/blob-allowlist.txt`, which is a
  reviewable change by design.

## License

Amussis is released under the [MIT License](LICENSE). Contributions are
accepted under the same terms.
