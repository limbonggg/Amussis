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
- [docs/development/DEVELOPMENT_PHILOSOPHY.md](docs/development/DEVELOPMENT_PHILOSOPHY.md) explains the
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

CI installs the same toolchain from `requirements/ci.txt`. Core-profile lanes
constrain the base install with `-c requirements/ci.txt`; full-profile lanes
constrain `.[full]` with `-c requirements/full.txt`. The `[full]` extras
(tree-sitter and its language pack, bandit, Pillow, defusedxml, PyYAML and
their transitives) are frozen in `requirements/full.txt`, so they stay out of
`requirements/ci.txt` (which would install them in every job, and the
core-profile lanes would then detect as a full install and stop exercising
the core-profile skips — `tools/ci/expected_skips.toml` declares a floor for
both profiles). Regenerate the core file from a deliberate toolchain install
and the full file with `uv pip compile pyproject.toml --extra full -c
requirements/ci.txt`; each file's header carries the exact commands. A
failure that reproduces only in CI is usually a tool-version or
missing-extras difference, not a test that is wrong.

## Development environment

- **VS Code Dev Containers / GitHub Codespaces:** `.devcontainer/devcontainer.json` starts from Python 3.11, creates `.venv`, runs `make setup`, installs the `[full]` extras under `requirements/full.txt`, and points VS Code at the virtualenv.
- **Editor formatting:** `.editorconfig` fixes UTF-8, LF endings, final newlines, 4-space indentation for code, 2-space indentation for YAML/JSON/TOML, and tabs for `Makefile`.
- **Interpreter pin:** `.python-version` selects Python 3.11, the required CI interpreter; the 3.13 lane is an early-warning check, not the supported floor.
- **Issue and PR templates:** bugs and feature requests use the structured forms in `.github/ISSUE_TEMPLATE/`; pull requests use `.github/PULL_REQUEST_TEMPLATE.md`. Include the exact commands and results for the gates you ran.

CI runs the suite on Windows without `make`. The equivalent setup there is:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements/ci.txt
python -m pip install -e ".[full]" -c requirements/full.txt
python -m pytest -q
```

## Gates

Every gate runs locally and as a job in `.github/workflows/ci.yml`:

| Command | Checks |
| --- | --- |
| `make lint` | `ruff check .` |
| `make typecheck` | `mypy` over its explicit `files` allowlist in `pyproject.toml`, not the entire tree |
| `make arch` | Import contracts in `.github/importlinter.ini` (the engine and intelligence layers must not import the app layer or tests) |
| `make ci-contracts` | Workflow/document contract tests and one lifecycle test |
| `make tests` | The test suite (`pytest -q`) |
| `make scan-blobs` | The binary gate: rejects binaries, archives and encoded payloads |
| `make package-smoke` | Builds a wheel, runs `twine check`, installs it into a throwaway venv and verifies the bundled docs match `docs/SKILL.md` and `docs/scoring.md` (POSIX only) |
| `make ci-fast` | `lint`, `typecheck`, `arch`, `ci-contracts`, `tests` |
| `make ci` | `ci-fast`, the suite again, and `package-smoke` |

Run `make ci` before pushing. If a gate cannot run on your machine, say which
one in the pull request instead of leaving it unmentioned. The gate targets do
not install the dev toolchain: run `make setup` once, or they stop with
`CI tools missing`.

Wall-clock budgets (`make arch-timing`) run on a schedule, not as a merge gate:
a slow shared runner is not a defect in the tree.

## Git hooks

`make setup` (or `make install-hooks`) installs the `pre-commit` hook from
`.githooks/`:

- `pre-commit` syncs `docs/SKILL.md` and `docs/scoring.md` into
  `amussis/data/global/` when either runtime document is staged, then runs the
  blob gate over the staged files.

If you cannot install the hook, the blob gate still runs in CI (`make
scan-blobs`) and fails the pull request on the same findings.

Commit history is user-facing: describe the change, not the process that
produced it. Existing subjects use `fix:`, `feat(scope):`, `docs:` and
`chore:`; follow that shape.

## Documentation

`docs/SKILL.md` and `docs/scoring.md` are the runtime documents bundled into
`amussis/data/global/`; `make sync-docs` regenerates those byte-for-byte copies,
and the pre-commit hook does it automatically when either file is staged. Edit
the `docs/` sources, never the bundled copies. `make package-smoke` fails if
they differ or if extra Markdown is bundled. User reference lives under
`docs/reference/`, contributor internals under `docs/development/`, and the
documentation landing page is `docs/README.md`; these files are not bundled.
`README.md` and `CHANGELOG.md` live at the root, and CI fixtures live under
`tools/ci/`.

## Tests

Add the regression test next to the existing tests for the area you changed
(`amussis/tests/` mirrors the package layout). A test that pins a bug should
fail before the fix and pass after it.

CI compares each test report against `tools/ci/expected_skips.toml`. A new skip that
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
