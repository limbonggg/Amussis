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

Additional jobs:
- `tests-windows`: the full suite on `windows-latest` without `make`, so the
  suite is proven where contributors actually run it.

Artifacts uploaded:
- `pytest-core-report`
- `pytest-full-report`
- `pytest-windows-report`
- `dist-packages`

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

### 3) CodeQL (`.github/workflows/codeql.yml`)

Triggers:
- `workflow_dispatch` only until public launch. Code scanning requires GitHub
  Advanced Security on a non-public repository, and this repository does not
  have it, so a dispatched run fails with "code scanning is not enabled".
  Re-enable the automatic triggers at launch.

Job:
- `analyze`
  - Python, `security-extended` query pack, build-mode `none`
  - Results go to the repository's code scanning dashboard once code scanning
    is enabled for the repository

Notes:
- Free for public repositories, using GitHub's own `github/codeql-action`.
- Not a required status check: it reports, it does not gate merges.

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

Required status checks:
- `CI / lint`
- `CI / typecheck`
- `CI / arch-contracts`
- `CI / ci-contracts`
- `CI / blob-scan`
- `CI / tests-core`
- `CI / tests-full`
- `CI / package-smoke`

Pull request policy:
- Require PRs before merging
- Require at least 1 approving review
- Dismiss stale approvals on new commits
- Require conversation resolution

Enforcement notes:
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
