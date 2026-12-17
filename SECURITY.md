# Security model

This repository is the source for Amussis. No package-index release has been
published yet (`dev/release/PUBLISHING.md` records that no tag has been pushed
and the release criteria are still owner-gated). The repository does contain an
owner-triggered, tag-gated trusted-publishing workflow,
`.github/workflows/pypi-publish.yml`: it runs on pushes of version tags matching
`v*`, rejects a tag that does not equal `v` plus the `pyproject.toml` version,
runs `make package-smoke`, and publishes that same verified `dist/` through
`pypa/gh-action-pypi-publish` using OIDC (`id-token: write`) and the `pypi`
GitHub environment. No PyPI API token is stored in the repository. Until a
release is published, installing means cloning this repository or installing
directly from a Git ref with `pip` or `uvx`. A branch ref is mutable input:
pin a commit or tag and review the source you install. Building from source
also runs the build backend and dependencies on your machine, so this is not a
proof of supply-chain integrity.

## What the tree enforces

| Gate | File | Rejects |
| --- | --- | --- |
| Blob gate | `.github/scripts/scan_blobs.py` | ELF, PE, Mach-O, Dalvik, WebAssembly, OLE compound files and Java/universal binaries; ZIP, gzip, bzip2, xz, 7z and RAR archives; every other non-text file without a sha256 in `.github/blob-allowlist.txt`; text above 1 MiB; quoted base64/hex literals above 512 characters; NUL bytes anywhere in the file; invalid UTF-8; symbolic links |
| CI gates | `.github/workflows/ci.yml` | the tree must pass the eight gating jobs: `lint`, `typecheck`, `arch-contracts`, `ci-contracts`, `blob-scan`, `tests-core`, `tests-full` and `package-smoke`. `ci-contracts` runs the workflow/Makefile/pyproject contract tests. `package-smoke` builds the wheel and sdist with the pinned build toolchain, runs `twine check`, installs the wheel with `[full]` into a throwaway venv, verifies the installed package from outside the source-tree import path, and checks the built artifacts, version, extras, package data and bundled docs. `tests-windows` and `tests-py313` are additional non-gating lanes |
| Gate review | `.githooks/pre-commit`, `.github/workflows/ci.yml`, `.github/scripts/scan_blobs.py` | the blob gate runs over staged files when the pre-commit hook is installed (`--staged`) and over the whole tracked tree in CI (`--all`). With a base ref, the script also supports an explicit operator-invoked protected-file mode (`--base REF --ref HEAD --allowlist-ref REF --protect-security-files`) that reports edits to the gate, its allowlist, `.github/workflows/ci.yml`, `.github/workflows/codeql.yml` and the hook as their own findings. Neither the pre-commit hook nor CI enables that mode by default |

The blob gate and its allowlist are ordinary repository files, so changing
either is a reviewable diff rather than a privileged operation. Nothing in this
repository claims that a pull request cannot alter its own gate; the point of
the gate is to make binary additions and weakening edits visible.

## What depends on repository settings, not the tree

- **Secret scanning and push protection** are GitHub repository features. No
  file in the tree enables them, and nothing in the tree proves whether they
  are on.
- **CodeQL** is configured in `.github/workflows/codeql.yml` and runs
  automatically on `push` to `main`, `pull_request`, a weekly schedule
  (Monday 05:43 UTC) and `workflow_dispatch`. It analyzes Python with the
  `security-extended` query pack and `build-mode: none`. Results reach the code
  scanning dashboard only when code scanning is enabled in repository settings;
  that setting is outside the tree and a green workflow does not prove it is
  enabled. CodeQL is reporting-only and is not a required merge check.
- **Branch protection, required reviews and merge queues** are configured
  outside the repository. The tree records the intended required CI contexts,
  but no file in the tree proves what GitHub enforces.
- **The `pypi` environment** is declared by the publish workflow along with
  `id-token: write` and a `contents: read` restriction. Any environment
  protection rules beyond that declaration are GitHub repository settings
  outside the tree and are not claimed here.

## What it does not do

- **It does not review Python code.** A commit can still add a backdoor to a
  module, or weaken a test, in plain text. The test suite exercises behaviour,
  but it is not a reviewer. CodeQL reports dangerous execution patterns but is
  not a reviewer and is not a required merge gate; a green tree does not prove
  that CodeQL findings are absent.
- **It does not sandbox the build.** Building from source runs the project's
  build backend and test tooling on your machine. Use a virtual environment and
  read the code you install.
- **It does not verify dependency *names*.** The blob gate blocks binary
  payloads and oversized text, but a dependency added to `pyproject.toml` is
  only visible as a diff; typosquatting is not detected here.
- **It does not protect a machine that scans hostile code.** Amussis reads
  repository content as input and is designed not to execute it unless the
  operator explicitly trusts plugin files, but a scanner is still software
  parsing untrusted input.

## Reporting

If you find a problem in this repository, open an issue at
<https://github.com/limbonggg/Amussis/issues>. Include the command, the target
path, and the smallest input that reproduces it. If the issue is exploitable,
say so in the title and avoid pasting live credentials or private repository
contents.
