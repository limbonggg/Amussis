# CI/CD Plan

This document defines the repository CI/CD operating model and required checks.

## Goals

1. Block merges unless quality gates pass.
2. Keep packaging built and smoke-tested on every change.
3. Keep expensive integration checks visible and reproducible.

## Workflows

### 1) CI (`.github/workflows/ci.yml`)

Triggers:
- `pull_request`
- `push` to `main`
- manual (`workflow_dispatch`)

Required jobs:
- `lint`:
  - `make lint`
- `typecheck`:
  - `make typecheck`
- `arch-contracts`:
  - `make arch`
- `ci-contracts`:
  - `make ci-contracts` (workflow/docs/policy contract tests)
- `blob-scan`:
  - `make scan-blobs` (binary, archive and encoded-payload gate)
- `tests-core`:
  - `make tests PYTEST_XML=pytest-core.xml`
- `tests-full`:
  - `make tests-full PYTEST_XML=pytest-full.xml`
- `package-smoke`:
  - `make package-smoke`
  - Builds the wheel and sdist with `python -m build --no-isolation` using
    the pinned `setuptools`/`wheel` in `requirements/ci.txt` (refusing to run
    if `build`, `twine`, `setuptools` or `wheel` do not match their exact pins)
  - Runs `twine check dist/*`
  - Installs the wheel with `[full]` into a throwaway `.pkg-smoke` venv under
    `requirements/ci.txt`, runs `python -m pip check`, then runs
    `.github/scripts/package_smoke.py` from the venv directory with
    `PYTHONPATH` cleared and `python -P` so the source checkout cannot shadow
    the installed package
  - The script verifies the wheel and sdist are the single version-matched
    artifacts, checks their metadata and package data directly, asserts the
    imported package and distribution metadata live inside the venv, validates
    the installed version, extras metadata and import probes for every extras
    group, verifies installed package data and bundled `docs/*.md` byte-match
    the source tree, and exercises the installed console script's `--version`
    and `--help` contract
  - The script then scans a throwaway fixture project with `amussis scan` and
    evaluates `amussis check --json --policy mechanical-only` against the
    scan it persisted: exit 0 or 3, with a JSON document that agrees with the
    exit code

Additional jobs:
- `tests-windows`: the full suite on `windows-latest` without `make`, so the
  suite is proven where contributors actually run it.
- `tests-py313`: the full suite on Ubuntu under Python 3.13 (non-required
  insurance lane; pyproject claims 3.12/3.13 support, CI otherwise pins 3.11).

Artifacts uploaded:
- `pytest-core-report` (retention 14 days)
- `pytest-full-report` (retention 14 days)
- `pytest-windows-report` (retention 14 days)
- `pytest-py313-report` (retention 14 days)
- `dist-packages` (retention 30 days)

Each test job also publishes its test counts (tests/failures/errors/skipped
from the JUnit report) to the job summary (`$GITHUB_STEP_SUMMARY`), so triage
does not require downloading artifacts.

## Dependency Updates and Supply Chain

Every third-party action reference is pinned to a full-length commit SHA with
its version tag in a trailing comment, and `requirements/ci.txt` freezes the
full CI toolchain closure (including `pip` itself) to exact `==` pins.
The packaging smoke gate refuses to build unless `build`, `twine`,
`setuptools` and `wheel` match their exact `requirements/ci.txt` pins, and it
builds with `--no-isolation` so the frozen toolchain is the one used.
Dependabot (`.github/dependabot.yml`) proposes weekly grouped updates for
both the `github-actions` and `pip` ecosystems; nothing auto-merges, so an
upstream breakage surfaces in a reviewable pull request rather than in a
contributor's CI run. The pip cache key includes `requirements/ci.txt`
alongside `pyproject.toml`, so a pin bump busts the cache.

### 2) Integration (`.github/workflows/integration.yml`)

Triggers:
- Nightly schedule (`17 04:00 UTC`)
- Manual (`workflow_dispatch`)

Jobs:
- `roslyn-integration`
  - Runs `make integration-roslyn`
  - Uses `.github/scripts/roslyn_stub.py` for deterministic CI payloads.
- `arch-timing`
  - Runs `make arch-timing`
  - Wall-clock budgets only; not a required check, because a slow runner is
    not a defect in this repository.

Notes:
- Integration workflow is intentionally separate from required PR checks.
- Failures should be triaged, but do not block normal merges by policy.
- On a scheduled run, a failed lane opens (or comments on) one deduplicated
  issue per exact failure combination (roslyn-only, timing-only, or both)
  via the `report-failures` job, so a silently rotting nightly lane
  surfaces where a human looks and each breakage shape stays distinct.
  That job alone holds `issues: write`.

### 3) CodeQL (`.github/workflows/codeql.yml`)

Triggers:
- `push` to `main`
- `pull_request`
- Weekly schedule (Monday 05:43 UTC)
- manual (`workflow_dispatch`)

This is a public repository, where code scanning is available without a paid
plan. The workflow file reports normally; results reach the code scanning
dashboard once code scanning is enabled under repository settings (a
repository-settings step, separate from this file). Until that setting is on,
runs report that code scanning is not enabled for the repository.

Job:
- `analyze`
  - Python, `security-extended` query pack, build-mode `none`
  - Results go to the repository's code scanning dashboard once code scanning
    is enabled for the repository

Notes:
- Free for public repositories, using GitHub's own `github/codeql-action`.
- Not a required status check: it reports, it does not gate merges.

### 4) Publish (`.github/workflows/pypi-publish.yml`)

Triggers:
- Push of a version tag matching `v*`

Job:
- `publish`
  - Requires the pushed tag to equal `v` + the `pyproject.toml` version
  - Ordered tag/version check → `make package-smoke` → publish
  - Runs `make package-smoke` (which builds the wheel and sdist with
    `--no-isolation` from the pinned toolchain, checks them with `twine`, and
    smoke-tests the installed wheel from outside the source-tree import path),
    then publishes that same verified `dist/` with
    `pypa/gh-action-pypi-publish` via OIDC trusted publishing
  - Uses the `pypi` GitHub environment with `id-token: write`; no PyPI API
    token is stored in the repository
  - Not a PR check; release timing and criteria live in
    `dev/release/PUBLISHING.md`

## Binary and blob policy

A committed binary or encoded payload is executable content nobody reviewed,
and text above the cap is a payload-smuggling channel. `.github/scripts/scan_blobs.py`
(stdlib only) enforces:

- executables, shared libraries, archives, bytecode and serialised objects
  (`.pkl`, `.joblib`, …) are rejected unconditionally;
- any other non-text file must match a sha256 registered in
  `.github/blob-allowlist.txt`;
- text files above 1 MiB, and quoted base64/hex literals above 512 characters,
  are rejected;
- symbolic links, NUL bytes and invalid UTF-8 are rejected.

The gate runs in three places: `blob-scan` in CI, on every staged file when
`.githooks/pre-commit` is installed, and over the tree on demand (`make scan-blobs`). With a
base ref, `--protect-security-files` additionally reports any edit to the gate,
its allowlist or the workflows that run it.

## Branch Protection Policy (`main`)

Required status checks (the context strings GitHub matches verbatim are the
bare job names):
- `lint`
- `typecheck`
- `arch-contracts`
- `ci-contracts`
- `blob-scan`
- `tests-core`
- `tests-full`
- `package-smoke`

Pull request policy (as currently enforced on `main`):
- Require PRs before merging (a direct push to `main` is rejected)
- Require the 8 status checks above

Deviation from the earlier draft policy, deliberate for a solo-maintainer
repository: no approving review is required (a lone maintainer cannot approve
their own pull requests), conversation resolution is not required, and admin
enforcement is off so the maintainer can recover a broken `main`. Tighten
these if a second maintainer joins.

Enforcement notes:
- Branch protection is active on `main` with the 8 required contexts above;
  there is no separate ruleset. GitHub matches the bare job-name strings
  verbatim (no `CI / ` prefix).
- Admin enforcement can be enabled later after workflow stability is proven.

## Local Parity Commands

Use the `Makefile` targets:

- `make ci-fast`: lint + typecheck + import contracts + workflow contracts + tests
- `make ci`: `ci-fast` + full tests + package smoke
- `make ci-contracts`: verify CI/workflow/docs contracts
- `make scan-blobs`: run the binary/blob gate over the tracked tree
- `make integration-roslyn`: run Roslyn-path integration parity tests
- `make arch-timing`: run the wall-clock architecture budgets

## Rollout

Phase 1 (immediate):
- Add workflows + local parity targets
- Enable branch protection with required CI checks

Phase 2 (stabilization):
- Monitor integration lane failures and tighten test selection as needed
- Expand mypy coverage gradually by directory

Phase 3 (hardening):
- Enable admin enforcement for branch protection if desired
- Add additional integration lanes (for example, real Roslyn emitter) when infra is available
