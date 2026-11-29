# Security model

This repository is a source-only snapshot of the Amussis codebase.
It has no package-index release and no publish workflow: installing it means
cloning this repository or installing directly from a Git ref with `pip` or
`uvx`. That avoids a package-index artifact surface, but it is not a proof of
supply-chain integrity — the build backend, the dependencies, and the mutability
of a branch ref all still run on your machine. Pin a commit and review the
source you install.

## What the tree enforces

| Gate | File | Rejects |
| --- | --- | --- |
| Blob gate | `.github/scripts/scan_blobs.py` | ELF, PE, Mach-O, Dalvik, WebAssembly, OLE compound files and Java/universal binaries; ZIP, gzip, bzip2, xz, 7z and RAR archives; every other non-text file without a sha256 in `.github/blob-allowlist.txt`; text above 1 MiB; quoted base64/hex literals above 512 characters; NUL bytes anywhere in the file; invalid UTF-8; symbolic links |
| Tests and gates | `.github/workflows/ci.yml` | the tree must pass the test suite plus the lint, typecheck, architecture-contract and blob-gate jobs |
| Gate review | `.githooks/pre-commit`, `.github/workflows/ci.yml` | the blob gate runs over staged files when the pre-commit hook is installed and over the whole tree in CI; with a base ref it reports edits to the gate, its allowlist, the workflows that run it and the hook as their own findings |

The blob gate and its allowlist are ordinary repository files, so changing
either is a reviewable diff rather than a privileged operation. Nothing in this
repository claims that a pull request cannot alter its own gate; the point of
the gate is to make binary additions and weakening edits visible.

## What depends on repository settings, not the tree

- **Secret scanning and push protection** are GitHub repository features, and
  they are not available yet: the API reports both as unavailable before the
  repository is public. Nothing in the tree enables them, and no file in the
  tree proves their state.
- **CodeQL** is kept in `.github/workflows/codeql.yml`, but its automatic
  `push`, `pull_request` and schedule triggers are disabled until public
  launch: code scanning requires GitHub Advanced Security on a non-public
  repository, and this repository does not have it. Only a manual dispatch can
  run the workflow, and a green tree does not prove that CodeQL ran.
- **Branch protection, required reviews and merge queues** are configured
  outside the repository.

## What it does not do

- **It does not review Python code.** A commit can still add a backdoor to a
  module, or weaken a test, in plain text. The test suite exercises behaviour,
  but it is not a reviewer, and CodeQL's automatic analysis is not running.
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
