# W8 CI/CD supply-chain repair — report

Worktree `/home/viclatez/w8-cicd`, branch `fix/ci-supply-chain-cicd`. Nothing
committed, nothing pushed. Scope honored: `.github/`, `requirements/ci.txt`,
Makefile install lines, `dev/ci_plan.md`, `amussis/tests/ci/test_ci_contracts.py`,
plus one CHANGELOG `[Unreleased]`/Added entry and an AGENTS.md topology
paragraph update (the 8 enforced contexts, non-required tests-windows,
CodeQL triggers, SHA-pinned/frozen supply chain). F5 (suite
deduplication) and F6 (python matrix) untouched — owner-reserved.

## F3 — supply-chain pinning

### Actions: 30/30 `uses:` SHA-pinned, verified via `gh api`

Verification command per action:
`gh api repos/<owner>/<repo>/git/refs/tags/<tag> --jq '.object.sha + " " + .object.type'`
(codeql-action's tag object is an annotated tag; dereferenced with
`gh api repos/github/codeql-action/git/tags/<tag-object-sha>`).

| action | tag | commit SHA (pinned) | uses count |
| --- | --- | --- | --- |
| actions/checkout | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` | 12 |
| actions/setup-python | v7.1.0 | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` | 11 |
| actions/upload-artifact | v7.0.2 | `cf430e030ddbb5b0abf93d22962f4752f3646cd9` | 4 |
| actions/setup-dotnet | v6.1.0 | `0f4a354dd5547a28c70b7853dbd95d5b67886e73` | 1 |
| github/codeql-action/init | v4.39.6 | `819595899d1cfe1cc8699600736abce75d59edb3` | 1 |
| github/codeql-action/analyze | v4.39.6 | `819595899d1cfe1cc8699600736abce75d59edb3` | 1 |

Each is a current upstream latest (checkout v7.0.1, setup-python v7.1.0,
upload-artifact v7.0.2, setup-dotnet v6.1.0 confirmed via
`gh api repos/<r>/releases/latest`; codeql-action `v4.39.6` is the newest
`v4.x.y` tag — its `releases/latest` points at a codeql-bundle tag instead).
Tags live in trailing comments (`# v7.0.1` style). Dependabot's
github-actions ecosystem maintains the SHAs.

### requirements/ci.txt frozen to `==`

Regenerated in a fresh Python 3.11 venv (`python3.11 -m venv`, install
`pytest mypy ruff import-linter build twine PyYAML` + upgraded pip, then
`pip freeze`). 49 exact pins: the seven direct tools plus the full transitive
closure, plus **`pip==26.3.1`** itself. Resolved versions relevant to the
audit: mypy 2.4.1, ruff 0.17.7, import-linter 2.17, build 1.6.1, twine 7.0.0,
pytest 9.2.0, PyYAML 6.0.4. Setuptools is deliberately not listed: it arrives
via pyproject build-system build isolation, outside this file (noted in the
file header). Header now documents regeneration and Dependabot ownership.
Honest residual: the `.[full]` extras (tree-sitter, bandit, Pillow,
defusedxml) still float above pyproject floors — ci.txt is used as `-c`
(never `-r` for extras), so it constrains only what it lists (PyYAML is
pinned and does bind the extras resolve). Fully freezing extras would mean
adding them to ci.txt, which would break the tests-core zero-extra install;
left as documented residual, not hidden.

### `--upgrade pip` (10 sites) — dropped, pip pinned instead

All 10 sites removed (8 in ci.yml, 2 in integration.yml, plus Makefile
install/package-smoke lines). Preferred route: `pip==26.3.1` is the first
line of ci.txt, so `python -m pip install -r requirements/ci.txt` installs
the frozen pip. Verified in a fresh py3.11 venv: installed pip reports
26.3.1, pytest 9.2.0, ruff 0.17.7, mypy 2.4.1. Bootstrap note: the runner's
bundled pip performs that first install transiently; it is not used to
resolve anything until the pinned pip replaces it before tools install.
Justification for not keeping a bounded upgrade: a bound would still float
within the bound; the pin is strictly stronger.

### package-smoke wheel install constrained

`Makefile` package-smoke now installs `"$$WHEEL[full]" -c requirements/ci.txt`
and no longer upgrades pip in the throwaway venv. Verified two ways:
built the wheel and installed `[full]` with `-c` into a fresh py3.11 venv
(PyYAML pinned 6.0.4, extras resolve, `tree_sitter_language_pack`/`defusedxml`/
`bandit`/`PIL`/`yaml` import), and `make package-smoke` end-to-end green
(exit 0, twine check + docs/metadata asserts passed). No conflicts surfaced;
py3.15 local run also green.

### Makefile install targets pointed at the pinned file

`install-ci-tools`: `pip install -r requirements/ci.txt` then
`pip install -e . -c requirements/ci.txt` (was 7 bare packages).
`install-full-tools`: same shape with `".[full]"`. Both `--upgrade pip`
lines deleted.

### Contract tests tightened (`test_ci_contracts.py`, 12 → 19 tests)

- `_bare_packages` no longer returns `[]` when any `-r`/`-c` token is present;
  bare tokens are reported on mixed lines too. Sole exemption kept: a pure
  `--upgrade pip` bootstrap line (documented in the docstring; no such line
  exists in the repo today). Probe test `test_bare_packages_rejects_mixed_requirement_lines`.
- New `test_makefile_pins_its_pip_installs` walks the Makefile too (with
  continuation-backslash and recipe `&&`/`$(PIP)` handling in the parser).
- New `test_every_workflow_action_is_sha_pinned`: every `uses:` must match
  `@[0-9a-f]{40}` and carry a trailing version comment.
- New `test_ci_requirements_are_exact_pins`: every non-comment line is `==`,
  and `pip==` must be present.
- Existing `setup-python@v7`/`setup-dotnet@v6` literal asserts updated to the
  full pinned references.

## F4 — Dependabot

`.github/dependabot.yml`: pip + github-actions, weekly (Monday 06:00 UTC),
one group each (`python-dev`, `github-actions`), commit prefix `ci`, no
auto-merge (no auto-merge configuration anywhere; contract test asserts
grouping + weekly + absence of auto-merge text). The pip entry is scoped
to `directory: "/requirements"` so `requirements/ci.txt` is scanned
directly rather than inferred via a first-level-subdirectory match from a
root configuration (the contract asserts this directory); pyproject's
dependency floors are deliberately out of Dependabot's remit here.

## F2 — CodeQL resurrection (workflow half)

Triggers restored: push to main, pull_request, weekly schedule
(`43 5 * * 1`), plus workflow_dispatch. Expired GHAS/non-public rationale
header deleted; replaced with accurate public-repo note. Kept non-required
(no branch-protection change; not in the 8 contexts). Actions pinned as
above. **Repo-settings half is NOT done by this change and is flagged for
the architect**: code scanning must be enabled under repository settings
(Security & analysis / Code scanning) or runs land with "Code scanning is
not enabled for this repository" (the exact failure of the two historical
runs). The workflow alone is insufficient to produce findings until that
setting is on.

## F8 — cache key + artifact retention

Every `cache-dependency-path` (10 sites: 8 with cache in ci.yml counting
tests-windows, 2 in integration.yml) now lists both `pyproject.toml` and
`requirements/ci.txt` (block-scalar form). Retention: JUnit uploads
`retention-days: 14` (core/full/windows), `dist-packages` `30`.

## F9 — Windows parity + blob-scan binding (new contract tests)

- `test_windows_pytest_invocation_matches_makefile_tests`: windows job's
  pytest line must equal the Makefile `tests` recipe normalized for the XML
  filename/`$(PYTEST_XML_FLAG)` — a future Makefile flag now fails here
  instead of silently missing Windows.
- `test_extras_assert_blocks_are_identical`: both extras guards identical
  modulo the report filename. (Found and fixed a real drift on the way:
  the Windows guard's error-string concatenation/indent differed; aligned it.)
- `test_blob_scan_job_command_is_bound`: `make scan-blobs` present, no
  `pip install` in the job.

## F10 — proportionate observability

- Step summary: each of tests-core/tests-full/tests-windows gained an
  `if: always()` step that parses its JUnit XML (stdlib only, no new deps)
  and appends tests/failures/errors/skipped to `$GITHUB_STEP_SUMMARY`.
  Snippet syntax-checked locally (`bash -n`) and executed against a sample
  XML (42/1/2/3 correct) and against a missing report (warns and exits 0 —
  a missing/malformed XML from an early-failed run must not red the job).
  Windows job uses `shell: bash` for this step only; the suite run itself
  stays default pwsh per the job's documented point.
- Integration failure reporting: new `report-failures` job in
  integration.yml — `needs` both lanes, runs only on
  `failure() && github.event_name == 'schedule'`, 5-min timeout, and is the
  **only** job with `permissions: issues: write`** (workflow top-level stays
  `contents: read`; verified by parsing the YAML). It builds a per-lane
  title, searches open issues by that title, and comments on the match or
  creates a new issue with the run URL. Least-privilege verified:
  roslyn-integration/arch-timing carry no job permissions (inherit
  contents:read), report-failures carries issues:write only.

## ci_plan.md alignment

- CodeQL section rewritten for restored triggers + the one remaining
  repo-settings step.
- Branch protection section now states enforced reality (verified live via
  `gh api repos/limbonggg/Amussis/branches/main/protection` during this
  work): protection active, 8 contexts required (`lint`, `typecheck`,
  `arch-contracts`, `ci-contracts`, `blob-scan`, `tests-core`, `tests-full`,
  `package-smoke` — note: bare job names, not the `CI / …` prefixed forms in
  the old doc), PR required, **no** approval count, **no** conversation
  resolution, admin enforcement off. Documented as a deliberate
  solo-maintainer deviation with a tighten-on-second-maintainer note. No
  rulesets exist (API returned `[]`).
- New "Dependency Updates and Supply Chain" section; retention + summary +
  failure-issue notes recorded.

## Checks run (all in `/home/viclatez/w8-cicd`)

- `yaml.safe_load` on all 3 workflows + dependabot.yml: OK.
- `make ci-contracts`: 19 passed + lifecycle invariant passed.
- `make lint typecheck arch scan-blobs`: clean
  (arch: 3 contracts kept; scan-blobs: clean).
- `make package-smoke`: green end-to-end.
- Fresh-venv install from frozen ci.txt (pip 26.3.1/pytest 9.2.0/ruff
  0.17.7/mypy 2.4.1) and constrained wheel-extras install: green.
- Grep sweeps: zero floating `uses:` refs, zero `--upgrade pip` sites,
  zero stale GHAS rationale strings.

## Honest limits

- Workflow behavior (SHA actions, summary steps, CodeQL triggers, the
  `report-failures` job, Dependabot opening PRs) is validated by YAML parse
  + local snippet execution only; it proves on the next CI runs after merge.
  In particular the deduplicating `gh issue` search query and the cache-key
  block-scalar form have not executed on GitHub yet.
- CodeQL produces nothing until the architect enables code scanning in
  repository settings (see F2 note).
- `[full]` extras beyond PyYAML still float above pyproject floors (see F3);
  the frozen closure covers the CI toolchain and pip, not the extras graph.
- Branch-protection facts were read live at fix time; if the protection rule
  changes, ci_plan.md needs the matching edit.

## Round 2 — Kilo review findings (PR #38), per-finding verdicts

Context: branch rebased onto main and pushed by the architect; the py313
lane (commits `8d84d28`/`7bebbf4`/`5f07c60`) landed on top of the round-1
work. All fixes below are uncommitted in `/home/viclatez/w8-cicd`.

### 1. Summary step `int()` crash — REAL, fixed

Evidence: the snippet caught `ET.ParseError` and missing-file, then called
`int(s.get("tests", "0") or 0)` unguarded. Local probe with
`tests="abc"`: before → `ValueError: invalid literal for int()… 'abc'`
(crash, step red); after → guarded `count()` returns 0 for that attribute,
other counts unaffected. Intent check: the step exists for observability
(`if: always()`), so it must never fail a job — same reasoning as the
existing missing/unreadable guards. Fix applied identically at all 4 sites
(core/full/py313/windows). Fail-pre/pass-post verified locally.

Public-reply basis: "Valid — the parse guard covered malformed XML but not
malformed attribute values. Counts now degrade per-attribute instead of
crashing the step; the step stays warn-and-continue."

### 2. tests-windows comment vs job behavior — REAL (as doc drift), fixed

Evidence: the py313 commit duplicated the Windows rationale comment
("Deliberately does NOT use `make`… default pwsh") verbatim above
`tests-py313`, which runs on `ubuntu-latest` and *does* use
`make tests-py313` with the default bash shell. The comment above
tests-windows itself is accurate; the copy above py313 was false. Fix: the
py313 block now carries its own rationale (early-warning, non-required);
the Windows comment block is unchanged and now unique. No behavior change.

Public-reply basis: "Valid as documentation drift introduced with the py313
lane — the Windows rationale had been copy-pasted above a Linux make-using
job. The py313 lane now documents its own early-warning purpose."

### 3. Integration dedup key — REAL (key was per-combination; docs said per-lane), clarified + title trimmed

Evidence (code read): `title="Integration lane failure: ${failures}"` where
`failures` concatenates every failed lane. So the dedup key is the exact
combination: roslyn-only, timing-only, both — up to three distinct issues,
not one per lane. That keying is defensible (each breakage shape stays
visible; a both-failed night doesn't hide inside the roslyn issue), but two
things were wrong: (a) the in-workflow comment and ci_plan both said "one
deduplicated issue per failed lane", which misdescribed the key; (b) the
roslyn-only title carried a trailing space (`…roslyn-integration `), making
the search string fragile. Fix: build `failed_lanes`, strip trailing
whitespace before forming the title; comment and ci_plan now say "per exact
failure combination (roslyn-only, timing-only, or both)". Behavior kept
deliberately — no merge of distinct shapes.

Public-reply basis: "Partially valid — the key was always the combined
title (per failure-combination, up to three issues), while the comment
claimed per-lane. We've kept the combination key on purpose (each breakage
shape stays separately visible) and corrected the comment/ci_plan wording;
the trailing-space title artifact is also fixed."

### 4. CRITICAL: pin contract misses chained second install — REAL, fixed

Evidence (probe against the pre-fix parser):
`_pip_install_args('pip install -r requirements/ci.txt && pip install requests')`
→ args `['-r', 'requirements/ci.txt', '&&', 'pip', 'install', 'requests']`,
`_bare_packages` → `[]` (the round-1 "stop at `&&`" change made it worse:
it stopped scanning exactly where the bare install began). All `&&`/`||`
chain shapes probed evaded; only bare-first ordering was caught.
Fix: `_pip_install_argsets()` splits each line on `&&`/`||`/`;`, scans every
segment as its own invocation (including `$(PIP)` normalization), and
`_pin_offenders` walks all argsets. Regression pin added:
`test_pin_contract_catches_chained_second_install` (probe file with the
exact chained line → offender naming `requests`). Fail-pre verified by the
probe above; pass-post by the new test + full contracts green.

Public-reply basis: "Valid and the most serious point — the walk scanned
only the first invocation per line, so a chained bare install evaded it.
The walker now splits chained commands and scans each segment; a regression
test pins the exact chained shape."

### 5. Extras-guard parity missed the py313 third copy — REAL, fixed

Evidence: `test_extras_assert_blocks_are_identical` iterated only
`("tests-full", "tests-windows")`; the py313 lane added a third copy of the
guard that the pin could not see. Fix: the test now walks every job,
collects all guards, asserts the three known carriers are present, and
requires all copies identical modulo report filename. (The three copies are
currently in sync modulo filename, so this is coverage, not a drift catch.)

Public-reply basis: "Valid — the py313 lane added a third copy of the
guard outside the pin's loop. The test now collects every guard in the
workflow so future copies are covered automatically."

### 6. ci.txt freeze completeness across platforms — REAL (transitives float), fixed

Round-2 verdict was wrong and is corrected here. The freeze was produced in
a Linux py3.11 venv, and `pip freeze` emits only what that venv resolved:
platform-gated transitives appear with their markers stripped or not at
all, so a marker-free file is *not* a fully frozen closure on other lanes.
Installed-metadata audit (round 3) found exactly two floating transitives
on Windows: `pywin32-ctypes>=0.2.0; sys_platform == "win32"` (keyring
25.7.0) and `colorama>=0.4; sys_platform == "win32"` (pytest 9.2.0) — both
absent from ci.txt, so the Windows lane resolved them fresh from PyPI,
unpinned. Green install ≠ frozen closure; the PR #38 SUCCESS lines prove
installability only. Symmetrically, `jeepney==0.9.0` (Linux-only via
keyring/SecretStorage) installed unused on Windows, and
`backports.tarfile`/`importlib_metadata` (`python_version < "3.12"`)
installed unused on the 3.13 lane. Fix: six pins now carry the markers
transcribed from the installed distributions' Requires-Dist —
`pywin32-ctypes==0.2.3; sys_platform == "win32"`, `colorama==0.4.6;
sys_platform == "win32"`, `jeepney==0.9.0; sys_platform == "linux"`,
`SecretStorage==3.5.0; sys_platform == "linux"`, `backports.tarfile==1.2.0;
python_version < "3.12"`, `importlib_metadata==10.2.0; python_version <
"3.12"` (versions = current latest for the two new pins, verified via
`pip index versions`). Marker evaluation verified locally per platform
(win32/py311 activates the first two; linux/py3.13 drops the version-gated
pair); a Linux dry-run resolve of the file yields 48 packages with the
Windows pair correctly absent. ci.txt header rewritten to state the
per-platform marker transcription instead of claiming marker-free sameness.

Public-reply basis: "Valid — the Linux freeze silently omitted two
Windows-only transitives (pywin32-ctypes, colorama), which the Windows lane
was resolving unpinned from PyPI; green only proved installability. Both
are now pinned with their platform markers, and the Linux/version-gated
pins carry their markers too so nothing installs unused off-platform."

### 7. tests-py313 missing from Makefile .PHONY — REAL, fixed

Evidence: `.PHONY` listed `tests`/`tests-full` but not `tests-py313`
(target at Makefile:111). A stray `tests-py313` file in the root would make
`make tests-py313` silently no-op. Fix: added to `.PHONY`;
`make -n tests-py313` now shows the real recipe.

Public-reply basis: "Valid — small hygiene miss from the py313 lane;
target is now declared phony like its siblings."

### Round-3 addendum: walker scope honesty (pipe/subshell/background)

The round-2 walker split on `&&`/`||`/`;` only. Probed residuals:
`pip install -r f | pip install requests` evaded (single segment, bare
`[]`); `(pip install requests)` evaded (token `(pip` never matches);
`&` backgrounding produced a false positive (`&`, `echo`, `done` reported
bare). Fix: split regex now `&&|\|\||;|\||&` (`||` before `|`), tokens
stripped of parentheses, so pipe/subshell/background bare installs are
caught and legitimate `&` lines stay clean (verified by probe). Regression
pin `test_pin_contract_catches_piped_and_subshell_installs` covers all
three shapes, fail-pre/pass-post. Residual hole, documented rather than
claimed covered: indirect invocation (`xargs pip install < list`,
`eval "$(…)"`-built commands) carries no `pip install` segment and is out
of the walker's scope — it remains a review-time concern, not a contracted
guarantee. Contracts now 21 passed.

### Round-2 checks

- `make ci-contracts`: 20 passed (incl. new chained-install regression pin).
- `make lint typecheck arch scan-blobs`: ruff clean, mypy clean (610 files),
  3 arch contracts kept, scan-blobs clean.
- YAML parse OK for ci.yml/integration.yml; summary-guard semantics probed
  fail-pre/pass-post locally.
- Docs: ci_plan dedup wording + ci.txt header marker note updated;
  AGENTS.md topology already accurate for the py313 lane (no change needed
  this round). Honest limit unchanged: GitHub-side behavior of the edited
  steps proves on the next CI run after push.
