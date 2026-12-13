# Convoy — CI/CD & GitHub-Workflow Audit

Scope (read-only): `.github/workflows/{ci,codeql,integration}.yml`, `dev/ci_plan.md`, `Makefile`,
`requirements/ci.txt`, `pyproject.toml`, `amussis/tests/ci/test_ci_contracts.py`, `AGENTS.md` CI topology.
Live evidence via authenticated `gh` (repo is public): run history, per-job durations, branch-protection
API, artifact inventory. `[live]` = verified against GitHub on 2026-12-12. `[known]` = tracked elsewhere,
not re-filed.

Headline numbers `[live]`: CI wall-clock **median 9.9 min** (n=15 completed; range 7.0–13.3). Per-job
medians over the last 12 runs: `tests-windows` **9.6m** (6.9–12.7), `tests-full` 5.2m, `tests-core` 4.9m,
everything else ≤0.6m. The board is Windows-bound, then doubled-Linux-suite-bound. Last 30 CI runs:
21 success / 7 cancelled / 1 failure / 1 in-progress. `tests-windows`: 0 failures in the 12-run sample
(11 success, 1 superseded-cancelled). Integration (scheduled): 15/15 success, ~30 s runs.

---

## F1 [P0 — CRITICAL] Documented required checks are not enforced: `main` is unprotected `[live]`

- Evidence: `dev/ci_plan.md:104-123` documents 8 required status checks, PR-required, ≥1 approval,
  stale-approval dismissal, conversation resolution. Live GitHub state contradicts every line:
  `GET /branches/main` → `"protected": false`; protection API → 404 "Branch not protected";
  `GET /rulesets` → `[]` (zero rulesets). `[live]`
- Effect: the entire gate topology (lint/typecheck/arch/ci-contracts/blob-scan/tests-core/tests-full/
  package-smoke as "required" per `dev/ci_plan.md:106-115` and `AGENTS.md:331-333`) is **advisory**.
  A direct push to `main` with a red board merges freely (`push` runs exist and succeed post-hoc;
  nothing can block them — `ci.yml:4-5` triggers on push to main but a push run cannot un-push).
- This is not a deliberate-design exception: `ci_plan.md:123` defers only *admin* enforcement
  ("can be enabled later after workflow stability is proven"); the requirements themselves are stated
  as policy in force. The stability precondition is now met by any measure (39 completed runs sampled,
  0 windows failures). Remediation is GitHub settings only (protection rule or ruleset naming the 8
  `CI / …` contexts verbatim), plus aligning `ci_plan.md` to whichever mechanism is chosen.
- Related: `delete_branch_on_merge=false` `[live]` — stale branches accumulate; trivial hygiene, same settings pass.

## F2 [P1 — HIGH] CodeQL is dead, and its disabling rationale expired at public launch `[live]`

- Evidence: `.github/workflows/codeql.yml:7-10` disables automatic triggers "before public launch"
  because code scanning "needs GitHub Advanced Security on a non-public repository", promising
  re-enable "at launch". Current trigger is `workflow_dispatch` only (`codeql.yml:14-15`).
  The repository **is public** (`visibility: "public"` `[live]`), where code scanning is free and
  GHAS is not required — the workflow's own header (`codeql.yml:5`) says so.
- Live state `[live]`: exactly 2 CodeQL runs ever, both `failure` (2026-11-26, `push` event — i.e.
  under a since-removed trigger), failing with "Code scanning is not enabled for this repository"
  (run-log verified). No scheduled run exists to catch rot in the `security-extended` pack either.
- Effect: the one automated dangerous-pattern reader (`codeql.yml:3-4`) has produced zero findings
  for the entire public life of the repo, while `ci_plan.md` §3 still describes the manual-only state
  as the plan. Fix is small: enable code scanning in repo settings, restore
  `push`/`pull_request`/`schedule` triggers, keep it non-required per policy (`ci_plan.md` §3 notes),
  and delete the stale header rationale.

## F3 [P1 — HIGH] Supply chain: nothing is pinned to an immutable reference

Three independent float layers, each verified:

1. **Actions are mutable-tag refs, not SHAs.** All 30 `uses:` across the three workflows resolve to
   floating majors — cross-workflow totals: `actions/checkout@v7` ×12 (ci.yml ×9, codeql.yml ×1,
   integration.yml ×2), `actions/setup-python@v7` ×11 (ci.yml ×9, integration.yml ×2),
   `actions/upload-artifact@v7` ×4 (ci.yml only), `github/codeql-action/{init,analyze}@v4` ×2,
   `actions/setup-dotnet@v6` ×1. Per file: ci.yml 22 uses, codeql.yml 3, integration.yml 5. Live upstream latest is already ahead within the major
   (`checkout v7.0.1`, `setup-python v7.1.0`, `upload-artifact v7.0.2`, `codeql-action v4.39.6`,
   `setup-dotnet v6.1.0` — a `@v7` ref today silently fetches a different commit than last month's run).
   Tags are re-pointable; SHA pinning is the standard control. Impact is bounded by the sound
   `permissions:` blocks (see Verified sound), but a compromised tag still executes with
   `contents: read` + runner access on every PR.
2. **CI toolchain is range-pinned, not exact.** `requirements/ci.txt:18-22`: `mypy>=2.4,<3`,
   `ruff>=0.6,<1`, `import-linter>=2.0,<3`, `build>=1.2,<2`, `twine>=7,<8` — only
   `pytest==9.2.0`/`PyYAML==6.0.4` are exact (`ci.txt:15-16`). The file itself concedes the
   consequence (`ci.txt:11-13`): "freeze them to `==` before relying on a red build being bisectable."
   A red build today cannot be bisected, because pip resolves the newest satisfying release each run.
3. **Runtime extras float above floors, and two steps float entirely.**
   - `.[full]` extras (tree-sitter, bandit, Pillow, defusedxml, PyYAML) carry floor-only ranges
     (`pyproject.toml:36-49`) and `requirements/ci.txt` constrains none of them, so
     `pip install -e ".[full]" -c requirements/ci.txt` (`ci.yml:152`) still resolves latest-allowed.
     Build backend likewise: `setuptools>=77.0` unbounded (`pyproject.toml:2`).
   - **Every** pip-installing step runs `python -m pip install --upgrade pip` with no version bound
     (8 sites in `ci.yml` — every job except `blob-scan`, which installs nothing — plus 2 in
     `integration.yml`; 10 total) — pip itself is a floating dependency. This is the one bare
     install the pin-contract deliberately exempts (`test_ci_contracts.py:168`: `_bare_packages`
     ignores `pip`/`setuptools`/`wheel` when `--upgrade` is present); see F4-notes in Verified
     sound for the contract's exact (narrower than its name suggests) guarantee.
   - `package-smoke` installs the built wheel's extras **without** the constraint file
     (`Makefile:121` `pip install "$$WHEEL[full]"`) — the one job whose purpose is proving the shipped
     artifact works resolves it under different rules than every other job.
   - Local onboarding diverges further: `make setup` → `install-ci-tools` (`Makefile:63`) installs
     bare `pytest mypy ruff import-linter build twine pyyaml` — no `-r`, no `-c`, unpinned. The
     workflow pin-contract (`test_ci_contracts.py:184`) walks `.github/workflows/` only, so neither
     the Makefile paths nor the constraints-file coverage are enforced anywhere. The contract is
     also weaker than its name: `_bare_packages` (`test_ci_contracts.py:157-179`) returns `[]`
     whenever *any* `-r`/`-c` token is present on the line, so a mixed line such as
     `pip install -r requirements/ci.txt some-bare-package` would pass; and `install-ci-tools` /
     `install-full-tools` (`Makefile:63-67`) and the `package-smoke` wheel install (`Makefile:121`)
     sit outside its walk entirely. Report the contract's guarantee as "no workflow line installs
     *only* bare packages" — not "all installs pinned."
- Fix direction: SHA-pin actions (Dependabot can maintain them — see F4), `pip freeze` the full CI
  closure to `==` in `requirements/ci.txt` (the regeneration command is already documented at
  `ci.txt:9`), bound or drop `--upgrade pip`, add `-c requirements/ci.txt` to the `package-smoke`
  wheel install, and point `install-ci-tools` at `-r requirements/ci.txt`.

## F4 [P1 — HIGH] No dependency-update automation; the scheduled lane cannot detect tool rot

- Evidence: no `.github/dependabot.yml`, no Renovate config (glob-verified absent). Combined with
  F3's floating ranges/tags, upstream drift is discovered only when a required job breaks on a PR —
  the worst possible time, attributed to the PR author.
- The one scheduled lane does not cover this: `integration.yml` runs only `roslyn-integration`
  (deterministic stub, `AMUSSIS_TEST_CSHARP_ROSLYN_CMD`, `integration.yml:18`) and `arch-timing`
  (wall-clock budgets). Neither runs `ruff check` or `mypy`, so a breaking `ruff 0.x`/`mypy 2.x→3`
  resolution is invisible nightly. Non-Python toolchains float the same way: `dotnet-version: "8.0.x"`
  (`integration.yml:31`, floating patch) and clippy at whatever `ubuntu-latest` ships — the skip
  manifest even documents depending on runner-image cargo+clippy (`dev/expected_skips.toml:582`),
  with the probe only detecting presence/absence, not version drift.
- Fix direction: Dependabot (pip + github-actions ecosystems, weekly, grouped) — which also supplies
  the SHA-pin maintenance F3 needs. Optionally add a weekly scheduled `ci.yml` dispatch on `main`
  so the full required board exercises fresh resolutions off-PR. (`gh` live note: the repo currently
  has no ignored-label or auto-merge configuration to complicate this.)

## F5 [P2 — MEDIUM] The Linux suite runs twice per push; Windows makes it three times

- Evidence: `Makefile:102-106` — `tests` and `tests-full` are byte-identical
  (`pytest -q $(PYTEST_XML_FLAG)`). The only difference between the jobs is the environment:
  `tests-core` installs `-e .` (no extras) vs `tests-full` installs `.[full]`
  (`ci.yml:148-154`). Same 13k tests, two Linux executions (`[live]` medians 4.9m + 5.2m), plus a
  third full execution on Windows (`[live]` median 9.6m, sets the board's 9.9m wall median).
- What each run uniquely proves: `tests-core` proves the zero-dependency install works and enforces
  the core-profile skip floor (`ci.yml:129`); `tests-full` proves extras resolution (import assert,
  `ci.yml:155-185`) and enforces the full-profile manifest. Both contributions are real — but
  neither requires executing the *identical passing majority* twice. Failure correlation between the
  two jobs is near-total; the delta is only env-dependent skips.
- Options (owner's call, deliberate-design respected): keep both executions but accept the ~5m as the
  price of the zero-dep proof; or demote `tests-core` to collection-floor + stdlib-import smoke
  (the manifest floor already exists to catch silent deselection — `ci.yml:124-128`) and let
  `package-smoke` (which installs `dist/*[full]` into a clean venv, `Makefile:119-123`) carry the
  install proof. Not re-filing the typecheck-ratchet subprocess cost here — `[known]`, in flight on
  a parallel branch (convoy-testquality R1/§6).
- Secondary: on merge, the push-to-main run re-executes the board already proven by the PR run on
  (usually) the same SHA. With per-ref concurrency (`ci.yml:13-15`) that duplication is not
  cancellable across refs. Standard GitHub practice; noted for the cost ledger, not a defect.

## F6 [P2 — MEDIUM] Python matrix is 3.11-only while the package advertises 3.12/3.13

- Evidence: all 11 `setup-python` uses pin `"3.11"` (e.g. `ci.yml:26,45,63,83,102,114,145,205,254`;
  `integration.yml:26,53`). `pyproject.toml:10` declares `requires-python = ">=3.11"` (unbounded)
  and classifiers for 3.12/3.13 (`pyproject.toml:21-23`). `ruff` targets `py311`
  (`pyproject.toml:90`), mypy `python_version = "3.11"` (`pyproject.toml:102`).
- Consequences: (a) 3.12/3.13-compatible is a claim with zero CI evidence — a 3.13-only deprecation
  or syntax tightening ships green; (b) the inverse drift already exists locally (dev/CI version
  skew is a known hazard class for this repo's AST-scanning gates, cf. convoy-testquality M4);
  (c) 3.11 reaches EOL in October 2027 — at that point the *only* tested interpreter is unsupported,
  and the change to matrix-test will be forced under time pressure rather than chosen.
- Fix direction: add a non-required 3.13 (and eventually 3.12) job on the `tests-full` shape —
  deliberately non-required to respect the "required jobs must never flake-block" doctrine — or trim
  the classifiers/`requires-python` to what is actually proven. Cheap insurance either way.

## F7 [P2 — MEDIUM] No release automation of any kind; version is hand-edited, changelog unenforced

- Evidence `[live]`: zero git tags, zero GitHub releases, PyPI `amussis` → 404 (not published).
  Version is a hardcoded literal `version = "0.1.1"` (`pyproject.toml:7`) with no dynamic-version
  hook; `dev/release/` contains only `RELEASE_NOTES_TEMPLATE.md`. There is no tag→build→publish
  workflow, no trusted-publishing (`id-token`) configuration, and no documented release runbook
  beyond the template.
- `CHANGELOG.md` itself is well kept (Keep-a-Changelog, active `[Unreleased]`) but **nothing enforces
  it**: no workflow references it (grep-verified), and `test_ci_contracts.py` does not check it — a PR
  can land user-visible changes with no changelog entry and stay green. Enforcement options: a
  `ci-contracts`-style test (CHANGELOG touched unless PR carries a no-changelog label) — proportionate,
  no new workflow needed.
- Long-term: the first real release will be a manual, multi-step, error-prone procedure invented under
  pressure. A minimal `release.yml` (tag-triggered: `make package-smoke` → upload artifacts →
  `gh release create`; PyPI via trusted publishing when/if published) is the sustainable shape.
  Owner's call on PyPI publication itself — not assumed wanted.

## F8 [P3 — LOW] Cache key ignores the constraints file; artifact retention unset

- **pip cache key.** Every job sets `cache: pip` with `cache-dependency-path: pyproject.toml`
  (`ci.yml:28,46,65,85,116,147,207,256`; `integration.yml:28,55`). `pyproject.toml` does not change
  when `requirements/ci.txt` pins change, so a pin bump does not bust the cache — setup-python can
  restore wheels resolved under the old pins. Low impact today (pip re-resolves against `-r`/`-c`
  anyway), but the key should include `requirements/ci.txt` to match what is actually installed.
- **Artifact retention.** No `retention-days` on any of the 4 `upload-artifact` steps
  (`ci.yml:132,188,239,266`), so the platform default applies. `[live]` verified 2026-12-12:
  every artifact's `expires_at` is exactly **run-created + 90 days** (run-anchored, not
  artifact-created — e.g. run `48959782875` created 09:49:32Z → all four of its artifacts expire
  2027-03-12T09:49:32Z, including one created 10:01:22Z), matching GitHub's public-repo 90-day
  default; no shorter org/repo override is in effect. ~642 artifacts stored at audit time (count
  grows live; `dist-packages` ~3.5 MB per run). On a public repo this is storage-cost-free but
  noise-accumulating; `retention-days: 14` for JUnit reports and 30 for `dist-packages` would keep
  triage history ample at a fraction of the clutter. (`if: always()` on uploads is correct and stays.)

## F9 [P3 — LOW] Windows job parity is protected by floors, not by contract

- Evidence: `tests-windows` deliberately bypasses `make` (`ci.yml:193-197` — sound rationale:
  no make on Windows runners; default pwsh is the point) and runs
  `python -m pytest -q --junitxml=pytest-windows.xml` directly (`ci.yml:218`). Two concrete drift
  channels follow. (a) **Gate bypass**: on Linux the suite enters via `make tests`/`tests-full`,
  which depend on `check-tools` (`Makefile:70-71,102-106`) — a tool-presence check. Windows invokes
  pytest directly, so any future required-tool check added to the Makefile gate path silently does
  not apply there; likewise a future `pytest` flag added to the Makefile targets is silently absent
  on Windows. (b) **Uncontracted invocation**: `test_ci_contracts.py:46-62` binds 7 jobs to exact
  `make` commands but does **not** include `tests-windows` or `blob-scan`, and asserts
  subset-membership rather than job-set equality — so the Windows pytest line can drift (`-q`
  dropped; junit path renamed, breaking the manifest step at `ci.yml:236`) with only the
  skip-manifest floor (`ci.yml:236`) as backstop. (`blob-scan`'s command is pinned nowhere in the
  contract tests — verified by grep — though its gate behaviour is thoroughly pinned by
  `test_scan_blobs.py`/`test_gitutil.py`; the same subset-vs-equality looseness applies.) The
  extras-resolution assert is duplicated verbatim in both jobs (`ci.yml:155-185` vs `222-236`) — a
  fix to one copy not mirrored to the other is the classic drift shape.
- Mitigation is one contract test: assert the Windows job's pytest line equals the Makefile `tests`
  invocation modulo the XML filename, and that both extras-assert blocks remain identical. Cheap;
  closes the last uncontracted seam in an otherwise contract-pinned workflow.

## F10 [P3 — LOW] Observability: strong skip governance, no flake or summary surface

- Present and good: JUnit XML uploaded `always()` from all three test jobs; bidirectional
  skip-manifest enforcement (unexpected skip = red, stale entry = red) wired in all three
  (`ci.yml:129,185,236`); `::error::` annotations for the extras-resolution failure.
- Absent: no flaky-test detection or rerun mechanism anywhere (zero `flaky`/`rerun`/`retry` hits
  across workflows, Makefile, pyproject, conftest) — a genuinely flaky test presents as unexplained
  red with no quarantine path and no history view; no `$GITHUB_STEP_SUMMARY` or test-report
  publishing, so CI failure triage means downloading XML artifacts (~642-artifact pile at audit
  time, F8);
  `arch-timing` as perf sentinel is nightly-only and non-required by deliberate, documented design
  (`integration.yml:43-47`; ~30 s `[live]` runs) — adequate for gross regressions, but nothing
  alerts on its failure (no issue-opening step), so a silently-rotting nightly lane is possible.
  Proportionate adds: step-summary test counts (one line from the JUnit XML already produced),
  a failures-only issue-opening step on the integration workflow, and — only if flakes actually
  appear — quarantine-via-manifest rather than rerun-until-green (which the repo philosophy
  explicitly rejects; respected here).

---

## Verified sound (do not re-audit)

- **Concurrency/cancellation**: `concurrency` + `cancel-in-progress: true` on both `ci.yml:13-15`
  and `integration.yml:11-13`, keyed per workflow+ref. `[live]` 7 of last 30 CI runs cancelled —
  all same-branch superseded pushes. Stale runs do not burn the board.
- **Per-job timeouts**: every job in all three workflows declares `timeout-minutes`
  (lint 10, typecheck 15, arch/ci-contracts/blob-scan 10, tests-core 25, tests-full 45,
  tests-windows 40, package-smoke 20, roslyn 20, arch-timing 10, codeql 20), enforced directory-wide
  by `test_every_ci_job_declares_a_timeout` (`test_ci_contracts.py:206-230`, walks every workflow file
  and is itself probe-tested). Headroom vs `[live]` medians is 3–7× — hang protection, not budget
  enforcement; acceptable, noted only for the ledger. No job relies on GitHub's 360m default.
- **Least-privilege permissions**: top-level `contents: read` in all three workflows
  (`ci.yml:10-11`, `integration.yml:8`, `codeql.yml:17`); CodeQL job adds only
  `security-events: write` + `actions: read` (`codeql.yml:25-28`). No workflow requests `id-token`,
  `pull-requests: write`, or any write scope it doesn't use.
- **Trigger hygiene**: no `pull_request_target` anywhere (grep-verified, zero hits); no `secrets.*`
  references in any workflow; `pull_request` + push-to-main + `workflow_dispatch` only (`ci.yml:3-8`).
  Fork PRs get a read-only token and no secrets — the standard safe shape.
- **No bare-package-only pip installs in workflows**: no workflow line installs bare packages
  *without* a requirements/constraints file — contract-enforced dir-wide by
  `test_every_workflow_pins_its_pip_installs` (`test_ci_contracts.py:184-202`). Exact scope of the
  guarantee (do not over-claim): `_bare_packages` (`test_ci_contracts.py:157-179`) returns `[]`
  whenever any `-r`/`-c` token is present, so a mixed bare+file line would pass; `--upgrade pip`
  (10 sites) is an explicitly exempted bare install, not a pinned one — it belongs to F3's floating
  inventory, not to this sound item. The Makefile install paths (`install-ci-tools`,
  `package-smoke` wheel) are outside the walk — F3.
- **Contract pinning of the workflow itself**: `test_ci_contracts.py` asserts job→`make` binding for
  7 of 9 ci.yml jobs (subset check — `tests-windows` and `blob-scan` unbound, F9),
  `actions/setup-python@v7` literal (a major bump fails CI until the contract is deliberately
  updated — good), triggers, the deterministic Roslyn stub path (`integration.yml:18`), timeouts,
  and the pip-pin discipline above. `blob-scan` installs nothing and runs stdlib-only (`ci.yml:99-107`,
  `Makefile:111-112`) — a scanner that cannot itself be supply-chain attacked.
- **Skip-manifest observability**: bidirectional JUnit check in all three test jobs
  (`ci.yml:129,185,236`) with collection floors — a silently deselected test class turns CI red.
  `tests-windows` 0 failures in sampled history `[live]`; its non-required status
  (`dev/ci_plan.md` additional-jobs §; `AGENTS.md:331-333`) is deliberate and currently costless —
  revisit only if its failure rate rises, since today it is the board's longest pole (F5).
- **Upload discipline**: all artifact uploads are `if: always()` (`ci.yml:131,187,238,265`) — reports
  survive failing runs, which is when they are needed.

---

## Top 5 (priority order)

1. **F1 — Enforce the documented branch protection.** `main` is unprotected `[live]`; the 8 required
   checks in `dev/ci_plan.md:106-115` currently gate nothing. Settings-only fix; do first.
2. **F3 — Pin the supply chain.** SHA-pin the 30 action refs, freeze `requirements/ci.txt` closure to
   `==` (its own comment at `ci.txt:11-13` asks for this), bound `--upgrade pip`, constrain the
   `package-smoke` wheel install (`Makefile:121`), point `install-ci-tools` at the pinned file.
3. **F2 — Resurrect CodeQL.** Repo is public `[live]`; the GHAS rationale (`codeql.yml:7-10`) expired
   at launch. Enable code scanning, restore push/PR/schedule triggers, delete the stale header.
4. **F4 — Add Dependabot (pip + actions) and a scheduled full-board run.** Without it, F3's pins rot
   silently and upstream breakage surfaces on contributor PRs instead of nightly.
5. **F5 — Decide the duplicated suite.** `make tests` ≡ `make tests-full` (`Makefile:102-106`) plus
   Windows = the suite runs 3× per push; board median 9.9m is Windows-bound, Linux-bound at 5m.
   Either accept consciously or demote `tests-core` to floor+smoke. (Typecheck-ratchet cost is
   `[known]`, in flight elsewhere — not this finding.)
