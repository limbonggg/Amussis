# Security model

This repository is the source of the Amussis codebase. There is no
package-index release: Amussis is distributed from this repository only.

Install from a Git ref with the one-line installer (`install.sh`),
`uv tool install`, `uvx`, or `pip`. The installer bootstraps `uv` when it is
missing, verifies the pinned SHA-256 of the `uv` installer it downloads, and
installs Amussis as a persistent `uv` tool; it does not use `sudo` and does not
edit your shell configuration unless you pass `--modify-path`. Piping a remote
script into a shell executes it, so inspect it first if you want to review the
code you run. Installing from a branch is convenient but is not a proof of
supply-chain integrity — the build backend, the dependencies, and the
mutability of a branch ref all still run on your machine. Pin `--ref` to a tag or
commit and review the source you install.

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

- **Secret scanning and push protection** are GitHub repository features
  configured outside the tree. Enable them in repository settings; no file in
  the tree proves their state.
- **CodeQL** is configured in `.github/workflows/codeql.yml`, which analyzes the
  Python tree on pushes to `main`, on pull requests, and on a weekly schedule,
  uploading results to the code scanning dashboard when repository code
  scanning is enabled. The workflow runs and reports; it is not a merge gate.
  Whether code scanning is enabled, whether GitHub default setup is also
  active, and whether any alert is open are repository settings and findings
  this tree cannot prove. A green tree does not prove that CodeQL ran or that
  no alert exists.
- **Branch protection, required reviews and merge queues** are configured
  outside the repository.

## What it does not do

- **It does not review Python code.** A commit can still add a backdoor to a
  module, or weaken a test, in plain text. The test suite exercises behaviour,
  but it is not a reviewer. The CodeQL workflow in this tree is configured to
  analyze Python, but it is a scanner that reports, not a gate: a green run is
  not proof that every path was reviewed.
- **It does not sandbox the build.** Building from source runs the project's
  build backend and test tooling on your machine. Use a virtual environment and
  read the code you install.
- **It does not verify dependency *names*.** The blob gate blocks binary
  payloads and oversized text, but a dependency added to `pyproject.toml` is
  only visible as a diff; typosquatting is not detected here.
- **It does not protect a machine that scans hostile code.** Amussis parses
  repository content as input, but it also runs real toolchains on that content
  by default. A normal Rust scan runs Cargo (`cargo clippy`, `cargo check`,
  `cargo doc`) at the workspace root, which compiles and executes workspace
  `build.rs` scripts and proc-macro crates with your privileges — exactly like
  running `cargo check` yourself — and a scan may run project-installed tools
  (`node_modules/.bin/…`) that the project supplied. `amussis scan` prints a
  preflight warning naming these surfaces before tools run, but that warning is
  not a consent gate. `--untrusted-project` switches to a restrictive mode in
  which each execution surface must be granted explicitly with
  `--allow-tool-execution <capability>` (see `docs/reference/trust.md`); without
  the grant the tool is refused and coverage is reduced. A scanner is still
  software parsing untrusted input, so do not scan a repository you would not
  run locally.

## Reporting

- **Non-sensitive bugs and feature requests:** open an issue at
  <https://github.com/limbonggg/Amussis/issues>. Include the command, the target
  path, and the smallest input that reproduces it.
- **Potentially exploitable or sensitive problems:** do **not** open a public
  issue with reproduction steps, exploitability, credentials, private
  repository contents, or any other technical detail. Public disclosure before
  a fix can put users at risk.
  - If the repository's Security tab offers **"Report a vulnerability"**
    (GitHub private vulnerability reporting), use it. That path is private and
    is the preferred channel when it is available.
  - This document does **not** assert that private vulnerability reporting is
    enabled, and no private mailbox is published here. If the Security tab has
    no private reporting option, open a minimal public issue that contains no
    technical detail — only a request for a private contact — and send the
    details through the private channel the maintainer provides in reply.
- **What to include once you have a private channel:** the affected command or
  component, the smallest reproducer, the observed impact, and the version or
  commit you tested. Never paste live credentials, tokens, or third-party
  private data.
- **What to expect:** maintainers triage private reports best-effort; there is
  no guaranteed response time or SLA, and no bug-bounty program. A fix is
  coordinated before public disclosure. Credentials or access tokens that may
  be exposed should be rotated regardless of whether the code is changed.
