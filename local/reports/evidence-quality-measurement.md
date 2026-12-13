# Review evidence-quality measurement — numbers only

Measurement date: 2026-12-12. Tool: amussis 0.1.1 from worktree
`/home/viclatez/w11-measure`, branch `measurement/evidence-quality` (HEAD
`b08d6b2`), Python 3.15.2 (`.venv` symlinked to the main checkout venv).
No production code was changed. This report makes no quota or weight
recommendation; each section states what its numbers imply and stops there.

Primary fixture: pytest (`https://github.com/pytest-dev/pytest.git`, shallow
clone, commit `31c93e405dc606df16555c12e75f86052e58a2ec`). Scanned tree is
`src/` (81 Python files, 40,382 LOC by `wc -l`; packet `total_files` 81,
`total_loc` 40382). This is inside the requested 20k–80k LOC band and has
genuine module structure (`_pytest/` with `_code`, `_io`, `_py`, `assertion`,
`config`, `mark` subpackages, plus ~45 top-level modules).

Ceiling probe fixture: Django (`https://github.com/django/django.git`,
shallow clone, commit `56b3b1bf02099ec86c6a4ef7ed17dd674689cedd`). Scanned
tree is `django/` (848 packet files, 166,702 LOC). Django is outside the
primary band on purpose: it tests whether the 100-file cap ever binds. All
headline tables are pytest; Django appears only where the pytest numbers
would otherwise be read as "the cap never binds".

## How the packets were produced (all three measurements share this)

`review --prepare` writes two artifacts under the project root:
`.amussis/query.json` (full packet the operator keeps) and a stamped blind
packet `.amussis/review_packets/review_packet_blind_<stamp>.json` (the file
reviewers read). On the pytest fixture the `evidence_files` lists are
byte-identical between the two (verified programmatically); the blind copy
strips `persona`, `historical_issue_focus`, `judgment_finding_counts`,
`mechanical_finding_counts`, `concern_signal_count`, score anchors, and the
`scan_evidence` section of `holistic_context`, but does not alter evidence
lists or `concern_signals`. Measurements below use `query.json` batch
`evidence_files` (equivalently, the blind packet's).

Each of the 20 dimensions has one investigation batch with one
`evidence_collector` family and one `evidence_files` list. The collector
runs uncapped (`max_files=None`); a single cap of 100
(`EVIDENCE_FILES_CAP` in `amussis/intelligence/review/prepare_batches_builders.py`)
is then applied, recording the dropped tail as
`evidence_files_truncated`. Scope filtering afterwards can only remove
out-of-scope paths (plus one `test_strategy` test-zone exception, §R1.4);
it does not rewrite `evidence_files_truncated`.

Reproduction (fixture discipline: state lives in the fixture's own
`.amussis/` because the tool requires the scan target inside the active
project root — an external `--state` outside a `.amussis/` directory is
refused, and `AMUSSIS_ROOT` pointing elsewhere is refused with "Scan target
is outside the active project root"):

```bash
# primary fixture
git clone --depth 1 https://github.com/pytest-dev/pytest.git /tmp/fixture-evidence/fixture
cd /tmp/fixture-evidence/fixture
AMUSSIS_ROOT=/tmp/fixture-evidence/fixture \
  /home/viclatez/w11-measure/.venv/bin/python -m amussis scan \
  --lang python --path src --no-badge
AMUSSIS_ROOT=/tmp/fixture-evidence/fixture \
  /home/viclatez/w11-measure/.venv/bin/python -m amussis --lang python review \
  --prepare --path src
# artifacts: .amussis/query.json + .amussis/review_packets/review_packet_blind_*.json

# ceiling probe (same two commands, django/ instead of src/)
git clone --depth 1 https://github.com/django/django.git /tmp/fixture-evidence/bigtest
cd /tmp/fixture-evidence/bigtest
AMUSSIS_ROOT=/tmp/fixture-evidence/bigtest \
  /home/viclatez/w11-measure/.venv/bin/python -m amussis scan \
  --lang python --path django --no-badge
AMUSSIS_ROOT=/tmp/fixture-evidence/bigtest \
  /home/viclatez/w11-measure/.venv/bin/python -m amussis --lang python review \
  --prepare --path django
```

All counts below are recomputed from `.amussis/query.json`
`investigation_batches[].evidence_files` (plus `evidence_files_truncated`
and `concern_signals` where noted). The uncapped collector outputs were
re-derived by calling each collector with `max_files=None` against the
packet's own `holistic_context`; on both fixtures the packet list equals
the uncapped list (pytest) or its first-100 prefix (Django, where capped)
after scope filtering, except for the 7-file `testing_api` scope difference
in §R1.4. Jaccard similarity is |A∩B|/|A∪B| over evidence sets. "Unique"
means a file appearing in exactly one dimension's evidence list; "shared"
means appearing in two or more.

## R1 — Evidence sharing matrix

### R1.1 Per-dimension table (pytest, primary)

| Dimension | Collector family | Listed files | Unique files | Shared files | Shared % |
|---|---|---:|---:|---:|---:|
| abstraction_fitness | abstractions | 54 | 0 | 54 | 100.0 |
| contract_coherence | abstractions | 54 | 0 | 54 | 100.0 |
| dependency_health | abstractions | 54 | 0 | 54 | 100.0 |
| logic_clarity | abstractions | 54 | 0 | 54 | 100.0 |
| low_level_elegance | abstractions | 54 | 0 | 54 | 100.0 |
| type_safety | abstractions | 54 | 0 | 54 | 100.0 |
| ai_generated_debt | ai_debt | 6 | 0 | 6 | 100.0 |
| incomplete_migration | ai_debt | 6 | 0 | 6 | 100.0 |
| cross_module_architecture | arch_coupling | 12 | 0 | 12 | 100.0 |
| authorization_consistency | authorization | 0 | 0 | 0 | — (empty) |
| convention_outlier | conventions | 27 | 0 | 27 | 100.0 |
| error_consistency | conventions | 27 | 0 | 27 | 100.0 |
| naming_quality | conventions | 27 | 0 | 27 | 100.0 |
| high_level_elegance | package_org | 17 | 0 | 17 | 100.0 |
| package_organization | package_org | 17 | 0 | 17 | 100.0 |
| design_coherence | state_design | 14 | 0 | 14 | 100.0 |
| initialization_coupling | state_design | 14 | 0 | 14 | 100.0 |
| test_strategy | testing_api | 37 | 0 | 37 | 100.0 |
| api_surface_coherence | testing_api | 37 | 0 | 37 | 100.0 |
| mid_level_elegance | workflow_seams | 24 | 0 | 24 | 100.0 |

Totals: 589 evidence slots (sum of listed) over 70 distinct files — mean
degree 8.41 dimensions per evidenced file. 70 of 81 files (86.4%) appear in
at least one evidence list; 0 files appear in exactly one dimension; all 70
appear in ≥2. 11 files (13.6%) never appear: `debugging.py` (404 LOC),
`faulthandler.py` (119), `helpconfig.py` (284), `monkeypatch.py` (490),
`nodeid.py` (119), `pastebin.py` (121), `scope.py` (91), `skipping.py`
(358), `stepwise.py` (219), `tracemalloc.py` (24),
`unraisableexception.py` (184) — all under `src/_pytest/`.

Sharing-degree distribution (#dimensions → #files): 2→3, 3→5, 4→1, 5→5,
6→13, 7→7, 8→6, 9→2, 10→6, 11→5, 12→5, 13→4, 14→6, 16→1, 19→1.
The single hottest file, `src/_pytest/config/__init__.py`, is invited in 19
of 20 dimensions (all except the empty `authorization_consistency`).
Next: `src/_pytest/_code/code.py` in 16; six files in 14 each
(`_code/source.py`, `approx.py`, `assertion/__init__.py`,
`config/argparsing.py`, `fixtures.py`, `mark/expression.py`).

Implication: on this fixture there is no dimension-private evidence at all.
Every file any reviewer is handed for any dimension is also handed to at
least one other dimension's reviewer, and the typical file is handed to
about eight. A quota or reorder decision cannot treat the 20 lists as 20
independent samples; they are 9 distinct lists (§R1.2) with heavy
cross-list reuse on top.

### R1.2 Collector families: 9 families serve 20 dimensions

| Collector family | Dimensions served | n | Listed (pytest) |
|---|---|---:|---:|
| abstractions | abstraction_fitness, contract_coherence, dependency_health, logic_clarity, low_level_elegance, type_safety | 6 | 54 |
| conventions | convention_outlier, error_consistency, naming_quality | 3 | 27 |
| ai_debt | ai_generated_debt, incomplete_migration | 2 | 6 |
| package_org | high_level_elegance, package_organization | 2 | 17 |
| state_design | design_coherence, initialization_coupling | 2 | 14 |
| testing_api | api_surface_coherence, test_strategy | 2 | 37 |
| arch_coupling | cross_module_architecture | 1 | 12 |
| authorization | authorization_consistency | 1 | 0 |
| workflow_seams | mid_level_elegance | 1 | 24 |

Within-family identity is exact on pytest: dimensions sharing a collector
receive the identical ordered list (verified: all 9 families, order included).
Consequently 22 of the 190 dimension pairs have Jaccard 1.000 — every
same-family pair (15 abstractions pairs + 3 conventions + 1+1+1+1+1) — and
0 additional pairs are identical.

Implication: the evidence mechanism distinguishes 9 collection strategies,
not 20. Six dimensions (30% of the rubric) are offered literally the same
file list in the same order; any difference in their scores or findings
comes from the prompt and the reviewer, not from differential evidence
selection. The `abstractions` collector also dominates volume: its 54 files
are 67% of the 81-file codebase handed to each of six reviewers.

### R1.3 Pairwise overlap beyond family identity (pytest)

Of 190 pairs: 171 share ≥1 file; 19 share none (all 19 involve the empty
`authorization_consistency` list — every non-empty pair overlaps). The 168
cross-family pairs have Jaccard median 0.224, mean 0.206, max 0.455
(`conventions` × `testing_api`, e.g. `naming_quality` × `test_strategy`:
20 shared files of 44 in union). Largest cross-family intersections:

| Pair (families) | Shared files | Jaccard |
|---|---:|---:|
| conventions × abstractions (e.g. naming_quality × type_safety) | 18 | 0.286 |
| abstractions × testing_api (e.g. logic_clarity × test_strategy) | 26 | 0.400 |
| abstractions × workflow_seams (e.g. type_safety × mid_level_elegance) | 23 | 0.418 |
| conventions × testing_api | 20 | 0.455 |
| abstractions × state_design (contained: all 14) | 14 | 0.259 |
| conventions × package_org | 12 | 0.375 |

Two containments worth naming: `state_design` (14 files) is a strict subset
of `abstractions` (54) — `initialization_coupling` and `design_coherence`
review nothing that the six abstractions dimensions do not also review.
`workflow_seams` (24) shares 23 of its 24 files with `abstractions`
(the exception is `src/_pytest/setuponly.py`, degree 2, also in
`arch_coupling`).

Full Jaccard matrix, regenerated programmatically from `evidence_files`
(rows/cols alphabetical; `auth` row/col is 0.00 except self, undefined for
the empty list):

```text
        abst  ai_g  api_  auth  cont  conv  cros  depe  desi  erro  high  inco  init  logi  low_  mid_  nami  pack  test  type
abstrac  1.00  0.09  0.40  0.00  1.00  0.29  0.12  1.00  0.26  0.29  0.22  0.09  0.26  1.00  1.00  0.42  0.29  0.22  0.40  1.00
ai_gene  0.09  1.00  0.10  0.00  0.09  0.06  0.20  0.09  0.18  0.06  0.05  1.00  0.18  0.09  0.09  0.11  0.06  0.05  0.10  0.09
api_sur  0.40  0.10  1.00  0.00  0.40  0.45  0.26  0.40  0.19  0.45  0.35  0.10  0.19  0.40  0.40  0.27  0.45  0.35  1.00  0.40
authori  0.00  0.00  0.00   .    0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00  0.00
contrac  1.00  0.09  0.40  0.00  1.00  0.29  0.12  1.00  0.26  0.29  0.22  0.09  0.26  1.00  1.00  0.42  0.29  0.22  0.40  1.00
convent  0.29  0.06  0.45  0.00  0.29  1.00  0.08  0.29  0.17  1.00  0.38  0.06  0.17  0.29  0.29  0.24  1.00  0.38  0.45  0.29
cross_m  0.12  0.20  0.26  0.00  0.12  0.08  1.00  0.12  0.13  0.08  0.12  0.20  0.13  0.12  0.12  0.20  0.08  0.12  0.26  0.12
depende  1.00  0.09  0.40  0.00  1.00  0.29  0.12  1.00  0.26  0.29  0.22  0.09  0.26  1.00  1.00  0.42  0.29  0.22  0.40  1.00
design_  0.26  0.18  0.19  0.00  0.26  0.17  0.13  0.26  1.00  0.17  0.11  0.18  1.00  0.26  0.26  0.31  0.17  0.11  0.19  0.26
error_c  0.29  0.06  0.45  0.00  0.29  1.00  0.08  0.29  0.17  1.00  0.38  0.06  0.17  0.29  0.29  0.24  1.00  0.38  0.45  0.29
high_le  0.22  0.05  0.35  0.00  0.22  0.38  0.12  0.22  0.11  0.38  1.00  0.05  0.11  0.22  0.22  0.14  0.38  1.00  0.35  0.22
incompl  0.09  1.00  0.10  0.00  0.09  0.06  0.20  0.09  0.18  0.06  0.05  1.00  0.18  0.09  0.09  0.11  0.06  0.05  0.10  0.09
initial  0.26  0.18  0.19  0.00  0.26  0.17  0.13  0.26  1.00  0.17  0.11  0.18  1.00  0.26  0.26  0.31  0.17  0.11  0.19  0.26
logic_c  1.00  0.09  0.40  0.00  1.00  0.29  0.12  1.00  0.26  0.29  0.22  0.09  0.26  1.00  1.00  0.42  0.29  0.22  0.40  1.00
low_lev  1.00  0.09  0.40  0.00  1.00  0.29  0.12  1.00  0.26  0.29  0.22  0.09  0.26  1.00  1.00  0.42  0.29  0.22  0.40  1.00
mid_lev  0.42  0.11  0.27  0.00  0.42  0.24  0.20  0.42  0.31  0.24  0.14  0.11  0.31  0.42  0.42  1.00  0.24  0.14  0.27  0.42
naming_  0.29  0.06  0.45  0.00  0.29  1.00  0.08  0.29  0.17  1.00  0.38  0.06  0.17  0.29  0.29  0.24  1.00  0.38  0.45  0.29
package  0.22  0.05  0.35  0.00  0.22  0.38  0.12  0.22  0.11  0.38  1.00  0.05  0.11  0.22  0.22  0.14  0.38  1.00  0.35  0.22
test_st  0.40  0.10  1.00  0.00  0.40  0.45  0.26  0.40  0.19  0.45  0.35  0.10  0.19  0.40  0.40  0.27  0.45  0.35  1.00  0.40
type_sa  1.00  0.09  0.40  0.00  1.00  0.29  0.12  1.00  0.26  0.29  0.22  0.09  0.26  1.00  1.00  0.42  0.29  0.22  0.40  1.00
```

Implication: family identity explains the perfect overlaps, but it is not
the whole story — even across families the median pair still shares over a
fifth of its union. The collectors draw on overlapping signal pools (e.g.
`pass_through_wrappers` feeds both `abstractions` and `workflow_seams`;
complexity hotspots feed both `abstractions` and `state_design`), so
splitting a family would not by itself produce disjoint evidence.

### R1.4 The one exception: scope piercing breaks family identity (Django probe)

On Django, `test_strategy` (46 files) and `api_surface_coherence` (39)
share a collector but not a list: the 7 extra `test_strategy` files are
`django/test/{__init__,client,html,runner,signals,testcases,utils}.py` —
TEST-zone files the scope filter admits only for `test_strategy`
(`filter_evidence_to_scope` test-zone pierce for the exact batch
`dimensions == ["test_strategy"]`). Jaccard 0.848, the only non-1.0
same-family pair on either fixture. All other same-family pairs remain
identical on Django, including under truncation (both lists truncate to the
same first 100).

Implication: family identity is the rule; the pierce is a deliberate,
narrow exception that creates the only dimension-unique evidence observed
anywhere in this measurement (those 7 files are each unique to
`test_strategy`, degree 1). On pytest the pierce fires on nothing
(`test_files` signal list is empty; both testing_api lists are 37).

### R1.5 Hotspot-only vs representative files (pytest)

Classification follows each collector's construction: a file is
*hotspot-direct* if it is named directly by a signal (god module, wrapper,
exception hotspot, …) and *representative* if it was pulled from a
directory profile to stand for its directory (`_representative_files_for_directory`,
3 per directory) or selected as one of a directory-diverse definition
sample. A file can be both (counted in each; "repr-only" below excludes
direct files).

| Family (pytest listed) | Hotspot-direct in list | Representative-only in list | Both | Buckets (signal → files emitted) |
|---|---:|---:|---:|---|
| arch_coupling (12) | 12 | 0 | 0 | god_modules 10, module_level_io 4, boundary_violations 1, deferred_import_density 0 (overlapping; 12 distinct) |
| conventions (27) | 13 | 14 | 4 | sibling outliers 6, exception hotspots 5, duplicate-cluster first-files 5, mixed-strategy-dir representatives 18 (naming-drift 0) |
| abstractions (54) | 54 | 0 | 0 | wrappers 20, indirection 20, wide params 20, complexity 20, facades 17, util 1, delegation 2, one-impl interfaces 4 files (typed-dict/shape/cycle 0) |
| testing_api (37) | 10 | 27 | 3 | critical-untested 10, definition-file diverse sample 30 (test_files 0, sync/async 0) |
| workflow_seams (24) | 24 | 0 | 0 | wrappers 20, module_level_io 4, one-impl 4, boundary 1 (23 overlap with abstractions) |
| package_org (17) | 0 | 17 | 0 | largest-dir representatives 9, coupling-cycle-dir representatives 24 emitted→17 distinct (flat-dir 0, root-peripheral 0) |
| state_design (14) | 14 | 0 | 0 | complexity[:10], error[:10] (5), signal-density[:10] (mutable globals 0) |
| ai_debt (6) | 6 | 0 | 0 | AI-debt file signals + deprecated markers + migration TODOs |
| authorization (0) | 0 | 0 | 0 | no auth-runtime files signaled |

R1 sharing percentages in this report cover `evidence_files` only
(589 slots / 70 distinct files). Reviewer-visible files additionally
include the 46 `design_coherence` concern-signal files (§R3.2): 589
evidence slots + 46 concern signals (all distinct files; 13 overlap that
batch's evidence list, 40 appear in some dimension's evidence list).

Across distinct evidenced files (70): every file is hotspot-direct in at
least one family (package_org contributes none). Representative-only files
exist only via `conventions` (14 slots incl. 4 also direct) and
`testing_api` (27 incl. 3 also direct) and `package_org` (17, the family's
entire list).

Implication: "representative sampling" is concentrated in three families;
the largest family (`abstractions`, 54) and the seam/state families are
pure hotspot lists — they name files because a detector fired there, never
to represent quiet code. A reviewer following only the handed lists sees
hotspots everywhere and representatives only where directory-level signals
happened to fire. The 11 never-evidenced files (§R1.1) are the complement:
no hotspot and no directory signal named them.

### R1.6 Django sharing, for scale (probe)

Django (848 files): 276 distinct evidenced files (32.5%), 572 never
evidenced (67.5%). Slots 1,196 listed (mean degree 1,196/276 = 4.33;
pre-cap 1,682 including truncated tails, 1,682/276 = 6.09). Degree distribution: 1→9, 2→74, 3→75, 4→5, 5→11, 6→50,
7→14, 8→13, 9→18, 10→3, 11→3, 12→1. Per dimension, unique counts are 0
everywhere except `cross_module_architecture` (2 unique:
`django/core/__init__.py`, `django/db/__init__.py`) and `test_strategy`
(7 unique, the pierce files). Hottest file `django/db/models/fields/__init__.py`
in 12 dimensions. Cross-family Jaccard median 0.027, mean 0.047, max 0.475
(`cross_module_architecture` × `mid_level_elegance`, sharing
boundary-violation/handoff signals); same-family pairs remain 1.000 (22
pairs) except the pierce pair (0.848).

Implication: at Django scale the cross-family overlap largely disappears
(median 0.03 vs pytest 0.22) because signal pools are bigger than family
lists, but the two structural facts persist: same-family lists are
identical (modulo the pierce), and dimension-unique evidence is still
essentially zero (9 of 276 files). Scale dilutes incidental overlap; it
does not create per-dimension evidence.

## R2 — Coverage ceiling (cap 100)

### R2.1 What the ceiling is

At import, a dimension's expectation is frozen as
`files_expected = len(evidence_files) + evidence_files_truncated`
(`expected_evidence_from_packet` → `persist_coverage_and_usage` in
`amussis/intelligence/review/importing/coverage.py`). Displayed coverage is
`|files_read ∩ evidence_files| / max(files_expected, |evidence_files|)`
(`_coverage_numbers` in `amussis/app/commands/review/coverage.py`). A
reviewer who reads every handed file therefore scores
`listed / (listed + truncated)` — 100% only when nothing was truncated.
Truncated files were never listed, so no reviewer behavior can earn credit
for them: the ceiling is a property of the packet, not the review.

### R2.2 Pytest: the cap never binds

Every pytest batch: `evidence_files_truncated` absent (0 dropped);
uncapped collector sizes equal listed sizes (max 54, `abstractions`).
Ceiling 100.0% for all 19 non-empty dimensions; `authorization_consistency`
has expected 0 (empty list — no denominator, coverage undefined, not 100%).

| Dimension | Listed | Truncated | Expected | Ceiling |
|---|---:|---:|---:|---:|
| abstraction_fitness (+5 abstractions dims) | 54 | 0 | 54 | 100.0% |
| conventions dims (×3) | 27 | 0 | 27 | 100.0% |
| testing_api dims (×2) | 37 | 0 | 37 | 100.0% |
| workflow_seams | 24 | 0 | 24 | 100.0% |
| package_org dims (×2) | 17 | 0 | 17 | 100.0% |
| state_design dims (×2) | 14 | 0 | 14 | 100.0% |
| arch_coupling | 12 | 0 | 12 | 100.0% |
| ai_debt dims (×2) | 6 | 0 | 6 | 100.0% |
| authorization | 0 | 0 | 0 | undefined (0/0) |

Why so far from the cap: upstream signal lists are themselves hard-capped
at 20 per signal (wrappers[:20], indirection[:20], wide-params[:20],
facades[:20], complexity clusters[:20], directory-diverse definitions
fixed at 30, state_design slices at 10). Even with zero overlap between
signals, `abstractions` could emit at most ~94 files (1+20+20+20+20+17
observed distinct 54 after dedup: wrappers/indirection/params/complexity
overlap heavily — e.g. the same hot files recur). The 100-cap is
structurally unreachable for most families at any size unless a signal list
without a 20-cap feeds them (see `conventions` on Django).

Implication (bounded): on a 40k-LOC, 81-file codebase the cap is inert —
coverage can theoretically reach 100% everywhere it is defined. This says
nothing about larger trees (§R2.3) and nothing about the upstream 20-caps,
which bind silently (no truncated-field disclosure exists for them; only
the 100-cap discloses).

### R2.3 Django probe: the cap binds for two families

| Dimension(s) | Listed | Truncated | Expected | Ceiling |
|---|---:|---:|---:|---:|
| convention_outlier, error_consistency, naming_quality | 100 | 114 | 214 | 46.7% |
| abstraction_fitness, contract_coherence, dependency_health, logic_clarity, low_level_elegance, type_safety | 100 | 24 | 124 | 80.6% |
| all other 10 dimensions | 2–49 | 0 | = listed | 100.0% |

Distribution over 20 dimensions: 11 at 100%, 6 at 80.6%, 3 at 46.7%.
A perfect reviewer (reads every handed file, nothing else counted) tops out
at 46.7% on the three conventions dimensions — more than half the
expectation (`files_expected` 214) names files the packet never listed.
The conventions collector reaches 214 uncapped because it aggregates
sibling-behavior outliers across 33 directories plus representatives for
each mixed-strategy directory (89 directories carry error strategies) —
inputs with no 20-cap. The abstractions collector reaches 124 uncapped
despite per-signal 20-caps, because its 11 signal buckets are numerous
enough that their union (108 distinct bucket files; 124 emitted slots
before dedup order) exceeds 100.

The `design_coherence` concern channel has its own cap
(`review_batch_max_files`, default 80): Django emits 80 `concern_signals`
with `concern_signals_dropped` 208 (total 288 signals; best achievable
signal visibility 27.8%). Pytest emits 46 with 0 dropped. Concern signals
attach only to `design_coherence`; their files are disjoint from that
batch's evidence_files on Django (0 overlap) and overlap 13/46 on pytest.

Implication: the ceiling distribution is bimodal by family, not gradual —
families either sit far below the cap (100% ceiling) or blow through it
(46.7% / 80.6%). Any coverage gate or score adjustment that assumes 100%
is reachable will misread conventions/abstractions coverage on large
trees as reviewer under-reading. Conversely, on pytest-scale trees the
cap provides no evidence rationing at all; rationing, such as it is,
happens upstream in the silent 20-caps.

## R3 — Cross-dimension duplicate incidence

### R3.1 Findings branch: not measurable on these fixtures (0 findings)

Neither fixture has any imported review findings: pytest state has 605
work items (585 scan-origin, 20 synthetic queue placeholders), 0
`review::*` items, empty `subjective_assessments`, no `dimension_coverage`;
packet `historical_review_issues` reports `total_review_issues: 0` and
every batch `historical_issue_focus.selected_count` is 0. Django likewise
has no review import (1,605 scan issues). There is therefore no
same-file-same-summary cross-dimension finding count to report — the
incidence rate is undefined (0/0), not zero. Producing findings would
require running an external review (the measured system never calls an LLM
itself) and importing them; that is outside a numbers-only packet pass and
would measure reviewer behavior as much as tool structure.

### R3.2 Structural precondition branch (pytest): same files invited everywhere

No import was performed and cross-dimension duplicate incidence is
unmeasured (R3.1). The numbers below are invitation overlap only and are
not a duplicate-incidence rate. Note the importer's own duplicate notion
differs from the spec's same-file-same-summary rule: it warns when the
same `identifier` is filed under multiple dimensions in one import
(`holistic_issue_flow.py`, RV-P2-5), keeping both findings. Issue IDs
embed the dimension (`holistic::<dimension>::<identifier>`), so
cross-dimension re-filing is charged separately by construction.

What can be measured without findings is the invitation structure — how
often the same file is handed to reviewers of different dimensions, which
is a necessary precondition for same-file findings under multiple
dimensions (multi-counting):

- 589 slots / 70 distinct files (8.41× redundancy). Every evidenced file is
  invited by ≥2 dimensions; median degree 8, mean 8.41, max 19
  (`config/__init__.py` — invited by every non-empty dimension).
- 171 of 190 dimension pairs share ≥1 file; 22 pairs share their entire
  list. 30 of 70 evidenced files (42.9%) are invited by ≥9 dimensions
  (degree distribution in §R1.1: 2+6+5+5+4+6+1+1 = 30; median degree 8).
- The design channel widens invitations further: `design_coherence`'s 46
  concern-signal files (all distinct) add 33 files not in its evidence list
  (13 overlap); 40 of the 46 concern files also appear in some other
  dimension's evidence list. Reviewer-visible union for `design_coherence`
  alone is 47 files (14 evidence + 46 concern − 13 both) vs 14 for
  `initialization_coupling`, its same-family sibling — the concern channel
  is the only per-dimension asymmetry besides the Django pierce.
- Prompt-side invitation: each batch prompt tells its reviewer to "explore
  the codebase freely" from that dimension's perspective, and the shared
  system prompt instructs reporting spanning issues "under the most
  impacted dimension" — but nothing in the packet de-duplicates evidence
  across dimensions. The identical-list pairs (§R1.2) mean two reviewers
  (or one reviewer running batches sequentially) receive the same files in
  the same order six times over for abstractions dimensions.

Implication (bounded): the precondition for multi-counting is maximal on
this fixture — there is no evidenced file that only one dimension's
reviewer was shown, so any file-level defect a reviewer notices has, by
construction, 1–18 other dimension invitations covering the same file.
Whether reviewers actually emit duplicate findings (same file, same or
similar summary, different dimensions) cannot be inferred from invitations
alone; R3.1's missing findings are exactly the missing measurement. On
Django the precondition weakens but persists: 267 of 276 evidenced files
are shared (mean degree 4.33 over listed slots, 6.09 pre-cap), hottest
file in 12 dimensions, 22 identical pairs unchanged.

## Limitations

- Two fixtures, one language (python), one scan each, defaults throughout
  (no `--dimensions` subsetting, no config overrides; `review_batch_max_files`
  at its default 80, anchor key unset — the latter affects score provenance,
  not evidence lists, which are identical in query and blind packets).
- Evidence lists depend on scan findings (state) for mechanical signals;
  a different scan profile or detector set would shift bucket contents,
  though family structure (identical lists, upstream 20-caps, 100-cap) is
  codefixed.
- Hotspot-vs-representative classification (§R1.5) replicates collector
  construction; files fed by multiple buckets are counted in each bucket
  and flagged as "both" where applicable.
- R3 measures invitations, not emitted findings (§R3.1).

## Reproduction of the analysis itself

```bash
# after the two prepare commands in "How the packets were produced":
/home/viclatez/w11-measure/.venv/bin/python - <<'PY'
import json, collections, itertools
q = json.load(open('.amussis/query.json'))  # run inside the fixture clone
batches = q['investigation_batches']
ev = {b['dimensions'][0]: list(b.get('evidence_files') or []) for b in batches}
file_to_dims = collections.defaultdict(list)
for d, files in ev.items():
    for f in files: file_to_dims[f].append(d)
# R1 per-dimension unique/shared; R2 listed/truncated/ceiling;
# R3 degrees, identical pairs, Jaccard -- all follow from ev + collectors above.
PY
```

Uncapped cross-check (verifies packet == collector output or its 100-prefix):

```bash
/home/viclatez/w11-measure/.venv/bin/python - <<'PY'
import json
from amussis.intelligence.review._context.models import HolisticContext
from amussis.intelligence.review.prepare_batches_collectors import _FILE_COLLECTORS
q = json.load(open('.amussis/query.json'))
ctx = HolisticContext.from_raw(q['holistic_context'])
for fam, fn in _FILE_COLLECTORS.items():
    print(fam, len(fn(ctx, max_files=None)))
PY
```
## CQ3 — Dead-export census (engine + base)

Census only; nothing deleted. Worktree `/home/viclatez/w11-measure`, branch
`measurement/evidence-quality`, HEAD `b08d6b26490a7690a46df5bf4e45fba6d301af10`.
Scope: 280 modules under `amussis/engine/` (228 files) + `amussis/base/`
(52 files); `amussis/languages/**` defining modules excluded per assignment.

### Method (AST-level, live tree — codebase-memory index not used as evidence)

Export surface per module: if the module defines `__all__`, the surface is
`__all__` (starred entries such as `*_LAZY_EXPORTS` expanded from the lazy
maps); otherwise all non-underscore top-level defs/assignments. Consumers:
all 1,868 `.py` files under `amussis/` plus `tools/arch/*.py`, partitioned
into production (`amussis/` minus tests/conftest) vs test
(`amussis/tests/`, `amussis/languages/*/tests/`, `tools/arch/test_*.py`,
conftest files). A name is used if any file other than its defining module
(a) `from <mod> import <name>`, (b) reaches it by attribute chain through an
imported alias (`import M` / `from pkg import M` then `M.name`), (c) reaches
it through a re-export facade by importing the facade's exported name
(name-level propagation, iterated to a fixpoint), (d) star-imports its
module (none occur: 0 star importers in the tree), or (e) `getattr(alias,
"name")` with a string literal (conservative). PEP 562 lazy facades are
parsed statically: `_LAZY_EXPORTS` dict literals (`{"N": ("mod", "N")}` in
`plan_state`/`plan_ops`), `_LAZY_EXPORT_GROUPS` tuples (`plan_triage`, 16
groups), and `__getattr__`-guarded relative imports (`_plan/sync/__init__.py`)
— 128 lazy edges over 125 source names. This matters: `plan_triage`'s lazy
surface is imported by app-layer consumers (e.g. `stage_policy.py` imports
`AutoConfirmStageRequest` from the facade), so defining names behind it are
live even though no file imports them from their defining module directly.
LOC burden = physical lines spanned by the defining statement (AST
lineno..end_lineno); facade re-export rows have no defining lines here (0)
and are counted separately below.

Rule note (assignment vs implementation): the assignment states "a name
re-exported by a facade counts as used if the facade itself is imported".
An earlier census pass implemented that literally (module-level import of
the facade marks every name it re-exports). Review showed this over-marks:
`app/commands/plan/triage/cmd.py` imports only `TriageScopeCorrupt` from
`plan_triage`, yet 7 defined names were marked live-prod solely through
that module import. The tables below use the stricter name-level rule
(facade-name import or attribute access only). Under the assignment's
literal module-level rule those 7 names would be live-prod; under the
name-level rule 3 are medium (test importers only) and 4 are high. Both
readings are recorded here; headline counts use the name-level rule.

Confidence: **high** = zero importers in production and tests (direct,
attribute, facade-name, lazy, star, or getattr paths all resolved).
**medium** = zero production importers, ≥1 test importer. Every high row
was additionally audited by whole-word text search across all consumer
files; all residual text hits are explained in "Audit notes" (docstring
mentions, `patch.object` targets, wrapper delegates, same-name
different-module classes, module `logger` constants) — none is an import.
Names needing manual disambiguation were left medium or flagged in notes
rather than forced.

Internal-use split: `Internal loads` counts load-context `Name` uses of the
name inside its own defining module (AST). Rows with 0 are
**internally-unused** (deletable in principle: no external importer and no
internal reference). Rows with ≥1 are **internal-only** (de-export
candidates: the name is used by its own module, so deleting it breaks that
module; only the export entry is removable, not the LOC). Headline example:
`QueueItemCommon` (71 lines) is the base class of live-prod
`WorkItemQueueItem`/`ClusterQueueItem`/`WorkflowStageItem`/
`WorkflowActionItem`/`SubjectiveDimensionItem` in the same file
(`_work_queue/types.py:112-146`) — internal-only, not deletable.
Similarly `ConfigKey` (27 internal loads) and `TrustDecision` (14).

### Headline counts (name-level rule)

| Surface | n |
|---|---:|
| Modules in scope | 280 |
| Total export rows (`__all__`/public surface) | 1,921 |
| Defined-here names (function/class/assignment in scope) | 1,229 |
| Facade re-export surface rows (imported into scope, defined elsewhere) | 692 |
| Live in production (direct, attribute, facade-name, or lazy name path) | 1,551 |
| Medium — test-only importers | 138 (86 defined-here + 52 surface) |
| **High — zero importers anywhere** | **232 (99 defined-here + 133 surface)** |
| Defined-here candidate LOC, high (total / internally-unused subset) | 946 / 208 (20 rows) |
| Defined-here candidate LOC, medium (total / internally-unused subset) | 1,209 / 367 (36 rows) |
| Public defs excluded by a module `__all__` (not exports) | 77 defs in 53 modules |

Framing for surface rows: of the 133 high surface rows, 116 share a name
whose defined row is live-prod (same symbol, unused facade alias — not dead
code); only 17 lack a live defined namesake. Of the 52 medium surface rows,
33 have a live-prod namesake and 19 do not. Surface rows are concentrated
in the plan facades (`plan_triage` 19 high, `plan_state` 13, `plan_ops` 7)
and ` _state.issue_semantics` (10 high / 8 medium),
`_plan.triage.strategist_data` (9/9), `_plan.lifecycle` (8), `_plan.sync`
(8/2), `_state.schema` (8). By area (defined-here): `amussis/base` 330
exports; `amussis/engine` 1,591 exports. Largest single defined-here
burdens: high — `QueueItemCommon` (71 lines, internal-only); medium —
`FileTextCache` (125 lines, `base.runtime_state`).

### High-confidence candidates (defined here; zero importers anywhere)

| Module | Name | Kind | Defining LOC | Internal loads | Split | Confidence |
|---|---|---:|---:|---:|---|---|
| amussis.base.config.schema | ConfigKey | class | 4 | 27 | internal-only | high |
| amussis.base.config.trust | TRUSTED_PLUGINS_KEY | assign | 1 | 6 | internal-only | high |
| amussis.base.config.trust | TrustDecision | class | 15 | 14 | internal-only | high |
| amussis.base.discovery.backup_rotation | DocumentPredicate | assign | 1 | 2 | internal-only | high |
| amussis.base.discovery.backup_rotation | backup_is_current | func | 13 | 1 | internal-only | high |
| amussis.base.discovery.file_paths | QUARANTINE_SUFFIX | assign | 1 | 3 | internal-only | high |
| amussis.base.discovery.file_paths | fsync_dir | func | 18 | 2 | internal-only | high |
| amussis.base.discovery.paths | DEFAULT_PATH | assign | 1 | 0 | internally-unused | high |
| amussis.base.discovery.paths | get_default_path | func | 17 | 1 | internal-only | high |
| amussis.base.discovery.source | find_js_and_jsx_files | func | 10 | 0 | internally-unused | high |
| amussis.base.discovery.source | find_ts_files | func | 5 | 0 | internally-unused | high |
| amussis.base.file_lock | LOCK_PATH_ERRNOS | assign | 6 | 1 | internal-only | high |
| amussis.base.file_lock | LOCK_RETRY_ERRNOS | assign | 7 | 1 | internal-only | high |
| amussis.base.git_context | GitContext | class | 6 | 4 | internal-only | high |
| amussis.base.output.logging_setup | LOG_LEVEL_NAMES | assign | 1 | 0 | internally-unused | high |
| amussis.base.output.terminal | SAFE_DISPLAY_LIMIT | assign | 1 | 2 | internal-only | high |
| amussis.base.output.terminal | SAFE_LIST_LIMIT | assign | 1 | 1 | internal-only | high |
| amussis.base.prompt_text | indent_fenced_block | func | 18 | 0 | internally-unused | high |
| amussis.base.rounding | IMPERFECT_DISPLAY_FLOOR | assign | 1 | 1 | internal-only | high |
| amussis.base.search.grep | ReadDiagnostic | class | 4 | 4 | internal-only | high |
| amussis.base.search.query_paths | set_query_file | func | 4 | 0 | internally-unused | high |
| amussis.base.tooling | TOOL_DIR | assign | 1 | 2 | internal-only | high |
| amussis.engine._plan.auto_cluster_sync_issue | AutoClusterSyncResult | class | 7 | 2 | internal-only | high |
| amussis.engine._plan.cluster_semantics | ACTION_TYPE_REFACTOR | assign | 1 | 2 | internal-only | high |
| amussis.engine._plan.cluster_semantics | ACTION_TYPE_REORGANIZE | assign | 1 | 2 | internal-only | high |
| amussis.engine._plan.cluster_semantics | cluster_allows_ephemeral_execution | func | 9 | 0 | internally-unused | high |
| amussis.engine._plan.constants | WORKFLOW_IDS | assign | 8 | 0 | internally-unused | high |
| amussis.engine._plan.constants | WORKFLOW_PRIORITY_ORDER | assign | 8 | 1 | internal-only | high |
| amussis.engine._plan.constants | is_workflow_id | func | 3 | 0 | internally-unused | high |
| amussis.engine._plan.policy.execution_constraints | EXECUTION_CONSTRAINTS | assign | 9 | 1 | internal-only | high |
| amussis.engine._plan.policy.stale | open_review_dimension_ids | func | 33 | 0 | internally-unused | high |
| amussis.engine._plan.scan_issue_reconcile | ReconcileResult | class | 10 | 10 | internal-only | high |
| amussis.engine._plan.schema | LastTriageSnapshot | class | 6 | 1 | internal-only | high |
| amussis.engine._plan.schema | PlanPayload | class | 33 | 0 | internally-unused | high |
| amussis.engine._plan.schema | StrategistBriefing | class | 19 | 1 | internal-only | high |
| amussis.engine._plan.schema | TriageStagePayload | class | 16 | 2 | internal-only | high |
| amussis.engine._plan.schema.version_upgrades | V8_SCHEMA_VERSION | assign | 1 | 2 | internal-only | high |
| amussis.engine._plan.schema.version_upgrades | migrate_deferred_to_skipped | func | 22 | 1 | internal-only | high |
| amussis.engine._plan.schema.version_upgrades | migrate_epics_to_clusters | func | 34 | 1 | internal-only | high |
| amussis.engine._plan.sync.defer_policy | DEFER_ESCALATE_AFTER_DAYS | assign | 1 | 1 | internal-only | high |
| amussis.engine._plan.sync.defer_policy | DEFER_ESCALATE_AFTER_SCANS | assign | 1 | 1 | internal-only | high |
| amussis.engine._plan.sync.triage_start_policy | TriageStartAction | assign | 1 | 1 | internal-only | high |
| amussis.engine._plan.triage.core | last_real_review_timestamp | func | 14 | 0 | internally-unused | high |
| amussis.engine._plan.triage.lifecycle | clear_triage_stage_skips | func | 5 | 1 | internal-only | high |
| amussis.engine._plan.triage.observe_batches | AutoClusterSample | class | 7 | 3 | internal-only | high |
| amussis.engine._plan.triage.observe_batches | sample_auto_clusters | func | 35 | 0 | internally-unused | high |
| amussis.engine._plan.triage.parsing | ShortIdMaps | class | 11 | 2 | internal-only | high |
| amussis.engine._plan.triage.protection | ProtectionState | class | 6 | 10 | internal-only | high |
| amussis.engine._plan.triage.review_coverage | coverage_open_ids | func | 3 | 0 | internally-unused | high |
| amussis.engine._plan.triage.review_coverage | find_cluster_for | func | 3 | 0 | internally-unused | high |
| amussis.engine._plan.triage.review_coverage | plan_review_ids | func | 3 | 0 | internally-unused | high |
| amussis.engine._plan.triage.stages.evidence_parsing | ClusterVerdict | class | 8 | 4 | internal-only | high |
| amussis.engine._plan.triage.stages.evidence_parsing | DecisionLedger | class | 5 | 2 | internal-only | high |
| amussis.engine._plan.triage.stages.evidence_parsing | VERDICT_KEYWORDS | assign | 10 | 1 | internal-only | high |
| amussis.engine._plan.triage.stages.evidence_parsing | parse_value_check_decision_ledger | func | 15 | 0 | internally-unused | high |
| amussis.engine._plan.triage.stages.records | ObserveAssessmentRecord | class | 8 | 2 | internal-only | high |
| amussis.engine._plan.triage.stages.records | ObserveRecord | class | 11 | 4 | internal-only | high |
| amussis.engine._plan.triage.stages.records | ReflectRecord | class | 13 | 2 | internal-only | high |
| amussis.engine._plan.triage.stages.records | StrategizeRecord | class | 9 | 3 | internal-only | high |
| amussis.engine._plan.triage.validation.backlog_decisions | BacklogDecisionKind | assign | 1 | 1 | internal-only | high |
| amussis.engine._plan.triage.validation.completion_decisions | find_all_trivial_clusters | func | 13 | 1 | internal-only | high |
| amussis.engine._plan.triage.validation.completion_decisions | first_missing_recorded_stage | func | 9 | 3 | internal-only | high |
| amussis.engine._plan.triage.validation.completion_decisions | required_completion_stages_valid | func | 8 | 1 | internal-only | high |
| amussis.engine._plan.triage.validation.organize_policy | LedgerMismatch | class | 21 | 5 | internal-only | high |
| amussis.engine._plan.triage.validation.reflect_accounting | analyze_reflect_issue_accounting | func | 25 | 1 | internal-only | high |
| amussis.engine._plan.triage.validation.reflect_accounting | observe_auto_skipped_ids | func | 20 | 1 | internal-only | high |
| amussis.engine._scoring.attribution | DEFAULT_ATTRIBUTION_MODE | assign | 1 | 3 | internal-only | high |
| amussis.engine._scoring.attribution | MAX_REASON_CHARS | assign | 1 | 1 | internal-only | high |
| amussis.engine._state.persistence_io | logger | assign | 1 | 1 | internal-only | high |
| amussis.engine._state.recovery | saved_plan_open_review_ids | func | 3 | 1 | internal-only | high |
| amussis.engine._state.recovery | saved_plan_review_ids | func | 37 | 2 | internal-only | high |
| amussis.engine._state.recovery | saved_plan_skipped_entries | func | 13 | 1 | internal-only | high |
| amussis.engine._state.schema | MigrationReport | class | 6 | 2 | internal-only | high |
| amussis.engine._state.schema | StateMigration | class | 6 | 4 | internal-only | high |
| amussis.engine._state.schema_types | ScoringIntegrity | class | 43 | 2 | internal-only | high |
| amussis.engine._work_queue.selection | filter_snapshot_items | func | 27 | 1 | internal-only | high |
| amussis.engine._work_queue.temporal | NEVER_RESOLVED | assign | 1 | 1 | internal-only | high |
| amussis.engine._work_queue.temporal | REOPENED | assign | 1 | 2 | internal-only | high |
| amussis.engine._work_queue.types | QueueItemBase | class | 6 | 1 | internal-only | high |
| amussis.engine._work_queue.types | QueueItemCommon | class | 71 | 5 | internal-only | high |
| amussis.engine._work_queue.types | QueueItemKind | assign | 7 | 3 | internal-only | high |
| amussis.engine._work_queue.types | SubjectiveDimensionItem | class | 13 | 1 | internal-only | high |
| amussis.engine._work_queue.types | WorkItemQueueItem | class | 2 | 1 | internal-only | high |
| amussis.engine._work_queue.types | WorkQueueGroups | assign | 1 | 0 | internally-unused | high |
| amussis.engine.contracts.review_dimensions.metadata | default_display_names_map | func | 8 | 0 | internally-unused | high |
| amussis.engine.contracts.zones | logger | assign | 1 | 5 | internal-only | high |
| amussis.engine.detectors.dupes | DuplicateEntry | class | 7 | 3 | internal-only | high |
| amussis.engine.detectors.dupes | DuplicateMember | class | 5 | 5 | internal-only | high |
| amussis.engine.detectors.dupes | MatchedPair | assign | 1 | 10 | internal-only | high |
| amussis.engine.detectors.dupes | PairKey | assign | 1 | 6 | internal-only | high |
| amussis.engine.detectors.patterns.security | ENV_LOOKUPS | assign | 13 | 1 | internal-only | high |
| amussis.engine.detectors.patterns.security | PLACEHOLDER_PREFIXES | assign | 1 | 1 | internal-only | high |
| amussis.engine.detectors.patterns.security | PLACEHOLDER_VALUES | assign | 16 | 1 | internal-only | high |
| amussis.engine.detectors.security.detector | logger | assign | 1 | 1 | internal-only | high |
| amussis.engine.detectors.test_coverage.heuristics | logger | assign | 1 | 3 | internal-only | high |
| amussis.engine.detectors.test_coverage.io | CoverageFileReadResult | class | 7 | 5 | internal-only | high |
| amussis.engine.hook_registry | HookResolutionStatus | assign | 1 | 1 | internal-only | high |
| amussis.engine.planning.types | PlanOutput | assign | 1 | 0 | internally-unused | high |
| amussis.engine.scorecard.policy | SUBJECTIVE_SCORECARD_ORDER_DEFAULT | assign | 20 | 1 | internal-only | high |

### Medium-confidence candidates (defined here; test-only importers)

Production code never imports these; tests do. Candidates for test-inlining
or a deliberate internal-API decision — not deletions by default.

| Module | Name | Kind | Defining LOC | Internal loads | Split | Confidence |
|---|---|---:|---:|---:|---|---|
| amussis.base.coercions | coerce_line_number | func | 12 | 2 | internal-only | medium |
| amussis.base.coercions | coerce_non_negative_float | func | 11 | 0 | internally-unused | medium |
| amussis.base.coercions | coerce_positive_float | func | 11 | 0 | internally-unused | medium |
| amussis.base.config.trust | plugin_digest | func | 6 | 2 | internal-only | medium |
| amussis.base.config.trust | reset_runtime_trust | func | 4 | 0 | internally-unused | medium |
| amussis.base.discovery.backup_rotation | parses_as_json_object | func | 12 | 1 | internal-only | medium |
| amussis.base.discovery.file_paths | SERVER_ONLY_PATH_HINTS | assign | 8 | 1 | internal-only | medium |
| amussis.base.discovery.paths | PROJECT_ROOT | assign | 1 | 0 | internally-unused | medium |
| amussis.base.discovery.paths | SRC_PATH | assign | 1 | 0 | internally-unused | medium |
| amussis.base.discovery.paths | read_code_snippet | func | 18 | 1 | internal-only | medium |
| amussis.base.discovery.source | clear_source_file_cache_for_tests | func | 4 | 0 | internally-unused | medium |
| amussis.base.discovery.source | file_cache_scope | func | 11 | 0 | internally-unused | medium |
| amussis.base.discovery.source | get_respect_gitignore | func | 3 | 0 | internally-unused | medium |
| amussis.base.exception_sets | EXIT_OK | assign | 1 | 0 | internally-unused | medium |
| amussis.base.exec_resolution | shim_argv | func | 13 | 0 | internally-unused | medium |
| amussis.base.exec_resolution | shim_command_line | func | 19 | 1 | internal-only | medium |
| amussis.base.file_lock | lock_error | func | 30 | 2 | internal-only | medium |
| amussis.base.optional_deps | has_module | func | 6 | 0 | internally-unused | medium |
| amussis.base.output.fallbacks | print_error | func | 3 | 0 | internally-unused | medium |
| amussis.base.output.logging_setup | LOG_LEVEL_ENV | assign | 1 | 1 | internal-only | medium |
| amussis.base.output.logging_setup | PACKAGE_LOGGER_NAME | assign | 1 | 1 | internal-only | medium |
| amussis.base.output.logging_setup | resolve_log_level | func | 36 | 1 | internal-only | medium |
| amussis.base.output.pluralize | plural_word | func | 7 | 1 | internal-only | medium |
| amussis.base.prompt_text | escape_line_breaks | func | 8 | 1 | internal-only | medium |
| amussis.base.registry | display_order | func | 3 | 0 | internally-unused | medium |
| amussis.base.registry | unregister_detector | func | 25 | 0 | internally-unused | medium |
| amussis.base.runtime_state | FileTextCache | class | 125 | 3 | internal-only | medium |
| amussis.base.runtime_state | make_runtime_context | func | 5 | 1 | internal-only | medium |
| amussis.base.search.grep | grep_files_containing | func | 33 | 0 | internally-unused | medium |
| amussis.engine._plan.cluster_semantics | EXECUTION_STATUS_DEFERRED | assign | 1 | 1 | internal-only | medium |
| amussis.engine._plan.cluster_strategy | strip_guidance_examples | func | 5 | 1 | internal-only | medium |
| amussis.engine._plan.policy.stale | review_issue_snapshot_hash | func | 6 | 0 | internally-unused | medium |
| amussis.engine._plan.promoted_ids | promoted_insertion_index | func | 10 | 0 | internally-unused | medium |
| amussis.engine._plan.refresh_lifecycle | derive_display_phase | func | 34 | 0 | internally-unused | medium |
| amussis.engine._plan.schema | IssueDisposition | class | 16 | 1 | internal-only | medium |
| amussis.engine._plan.schema.version_upgrades | V7_SCHEMA_VERSION | assign | 1 | 3 | internal-only | medium |
| amussis.engine._plan.schema.version_upgrades | migrate_synthesis_to_triage | func | 38 | 1 | internal-only | medium |
| amussis.engine._plan.schema.version_upgrades | migrate_v5_to_v6 | func | 38 | 1 | internal-only | medium |
| amussis.engine._plan.schema.version_upgrades | upgrade_plan_to_v7 | func | 59 | 1 | internal-only | medium |
| amussis.engine._plan.sync.workflow | sync_score_checkpoint_needed | func | 22 | 0 | internally-unused | medium |
| amussis.engine._plan.triage.observe_batches | group_issues_into_observe_batches | func | 34 | 0 | internally-unused | medium |
| amussis.engine._plan.triage.plan_state_access | ensure_cluster_map | func | 8 | 0 | internally-unused | medium |
| amussis.engine._plan.triage.plan_state_access | normalized_issue_id_list | func | 5 | 0 | internally-unused | medium |
| amussis.engine._plan.triage.review_coverage | undispositioned_triage_issue_ids | func | 6 | 1 | internal-only | medium |
| amussis.engine._plan.triage.validation.completion_decisions | manual_cluster_names | func | 2 | 1 | internal-only | medium |
| amussis.engine._plan.triage.validation.completion_decisions | validate_cluster_dependency_cycles | func | 7 | 1 | internal-only | medium |
| amussis.engine._plan.triage.validation.enrich_quality | EnrichQualityIssue | class | 8 | 8 | internal-only | medium |
| amussis.engine._plan.triage.validation.organize_policy | ActualDisposition | class | 22 | 9 | internal-only | medium |
| amussis.engine._scoring.attribution | MAX_DETECTOR_KEY_CHARS | assign | 1 | 3 | internal-only | medium |
| amussis.engine._scoring.attribution | MAX_TOP_MOVERS | assign | 1 | 1 | internal-only | medium |
| amussis.engine._scoring.attribution | Mover | class | 13 | 3 | internal-only | medium |
| amussis.engine._scoring.attribution | ScoreAttribution | class | 61 | 2 | internal-only | medium |
| amussis.engine._scoring.attribution_diff | SCOPE_RESOLUTION_KINDS | assign | 4 | 2 | internal-only | medium |
| amussis.engine._scoring.detection | detector_pass_rate | func | 14 | 0 | internally-unused | medium |
| amussis.engine._scoring.policy.core | DetectorScoringPolicy | class | 7 | 10 | internal-only | medium |
| amussis.engine._scoring.policy.core | FAILURE_STATUSES_BY_MODE | assign | 16 | 1 | internal-only | medium |
| amussis.engine._scoring.policy.core | FILE_BASED_DETECTORS | assign | 5 | 2 | internal-only | medium |
| amussis.engine._scoring.policy.core | SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS | assign | 1 | 1 | internal-only | medium |
| amussis.engine._scoring.policy.core | SECURITY_EXCLUDED_ZONES | assign | 1 | 1 | internal-only | medium |
| amussis.engine._scoring.policy.core | SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL | assign | 1 | 1 | internal-only | medium |
| amussis.engine._scoring.policy.core | TIER_WEIGHTS | assign | 6 | 0 | internally-unused | medium |
| amussis.engine._scoring.policy.core | register_scoring_policy | func | 10 | 0 | internally-unused | medium |
| amussis.engine._scoring.policy.core | unregister_scoring_policy | func | 16 | 1 | internal-only | medium |
| amussis.engine._scoring.results.core | compute_dimension_scores | func | 16 | 0 | internally-unused | medium |
| amussis.engine._state.recovery | recover_state_from_saved_plan | func | 5 | 0 | internally-unused | medium |
| amussis.engine._state.schema | STATE_MIGRATIONS | assign | 5 | 1 | internal-only | medium |
| amussis.engine._state.schema | repair_state_document | func | 49 | 1 | internal-only | medium |
| amussis.engine._state.schema | validate_work_item | func | 37 | 2 | internal-only | medium |
| amussis.engine._work_queue.issues | impact_label | func | 11 | 0 | internally-unused | medium |
| amussis.engine._work_queue.selection | items_for_visibility | func | 30 | 1 | internal-only | medium |
| amussis.engine.contracts.review_dimensions.metadata | configure_subjective_dimension_providers | func | 15 | 0 | internally-unused | medium |
| amussis.engine.contracts.review_dimensions.metadata | load_subjective_dimension_metadata | func | 3 | 2 | internal-only | medium |
| amussis.engine.contracts.review_dimensions.metadata | reset_subjective_dimension_providers | func | 6 | 0 | internally-unused | medium |
| amussis.engine.contracts.zones | REVIEW_COVERAGE_EXCLUDED_ZONES | assign | 3 | 0 | internally-unused | medium |
| amussis.engine.contracts.zones | REVIEW_SELECTION_EXCLUDED_ZONES | assign | 1 | 0 | internally-unused | medium |
| amussis.engine.contracts.zones | ZonePolicy | class | 11 | 7 | internal-only | medium |
| amussis.engine.contracts.zones | zone_removes_findings | func | 14 | 1 | internal-only | medium |
| amussis.engine.detectors.coupling | CouplingEdgeCounts | class | 9 | 4 | internal-only | medium |
| amussis.engine.detectors.security.detector | SecurityScanCount | class | 18 | 2 | internal-only | medium |
| amussis.engine.detectors.test_coverage.degradation | MAX_REPORTED_FILES | assign | 1 | 1 | internal-only | medium |
| amussis.engine.detectors.test_coverage.io | clear_coverage_read_warning_cache_for_tests | func | 3 | 0 | internally-unused | medium |
| amussis.engine.hook_registry | HookResolution | class | 26 | 6 | internal-only | medium |
| amussis.engine.hook_registry | get_lang_hook | func | 11 | 0 | internally-unused | medium |
| amussis.engine.planning | get_next_item | func | 8 | 0 | internally-unused | medium |
| amussis.engine.planning | get_next_items | func | 9 | 0 | internally-unused | medium |
| amussis.engine.planning.render_sections | format_plan_item | func | 21 | 3 | internal-only | medium |

### Audit notes (why these rows are not false positives, and known traps)

- `fsync_dir`, `TOOL_DIR`, `migrate_deferred_to_skipped`: external text hits
  are docstring/`reason=` strings or `patch.object(versioning_mod, "TOOL_DIR")`
  monkeypatch targets — no import. `fsync_dir` is used inside its own module
  (2 internal loads); external-name death only.
- `_plan.scan_issue_reconcile.ReconcileResult` vs
  `_plan.sync.pipeline.ReconcileResult` vs `plan_ops.ReconcileResult`:
  three distinct classes share the name. Consumers import the `plan_ops`
  facade name (backed by `sync.pipeline`, live-prod); the
  `scan_issue_reconcile` class and the `_plan.sync` package surface row have
  no importers. `_plan.sync.ReconcileResult` (surface, high) would be live
  only if something imported the sync package attribute — nothing does.
- `_plan.triage.review_coverage.{coverage_open_ids,find_cluster_for,plan_review_ids}`:
  3-line wrappers delegating to `snapshot.*` same-named functions, with 0
  internal loads in `review_coverage` itself (internally-unused rows above).
  Consumers import these names from `plan_triage`, which eagerly binds the
  `snapshot` versions (live-prod); the `review_coverage` lazy group exports
  six *other* names, not these three.
- The 7 module-level-rule reversals (see Rule note): `EnrichQualityIssue`,
  `manual_cluster_names`, `validate_cluster_dependency_cycles` → medium
  (1 test importer each); `first_missing_recorded_stage`,
  `find_all_trivial_clusters`, `required_completion_stages_valid`,
  `observe_auto_skipped_ids` → high. All seven were previously live-prod
  solely via `facade plan_triage.<name> imported by .../triage/cmd.py`,
  where `cmd.py:9` imports only `TriageScopeCorrupt`.
- `logger` rows (`_state.persistence_io`, `contracts.zones`,
  `detectors.security.detector`, `detectors.test_coverage.heuristics`):
  module-level `logging.getLogger(...)` constants exported via `__all__`;
  whole-word hits elsewhere are other modules' own `logger` names. External
  death only; internal use is unaffected (internal-only split).
- `_state.schema_types.ScoringIntegrity` (43 lines incl. fields, 2 internal
  loads): referenced only inside `schema_types` itself plus a docstring
  mention in `_scoring/state_integration_denominators.py`.
  `_plan.schema.StrategistBriefing`: hits are prompt-text strings naming the
  JSON contract, not imports.
- Cross-check limit: dynamic import (`importlib.import_module` with computed
  strings, plugin loading) can reach names without any static edge; none was
  found targeting these rows by text audit, but a name loaded purely by
  computed string remains possible in principle — another reason this is a
  census, not a deletion list.
- State facades (`amussis.state_io` 38 names, `amussis.state_ops` 51 names
  per their `__all__` at `state_io.py:54` / `state_ops.py:78`): every name
  reaching them was resolved through the fixpoint above (e.g.
  `state_ops.work_items_of` ← `state_io.work_items_of` ←
  `_state.schema.work_items_of`); no `state_io`/`state_ops` surface row
  needed manual disambiguation.

### Reproduction

The census script is persisted beside this report (not committed code):
`local/reports/cq3-census.py` (522 lines, identical copy in both report
trees). It reads the live tree at `/home/viclatez/w11-measure` (280 target
modules, 1,868 consumer files) and prints the counts above to stdout/stderr
plus `/tmp/census-out.json`.

```bash
/home/viclatez/w11-measure/.venv/bin/python   /home/viclatez/w11-measure/local/reports/cq3-census.py
grep -rn "<candidate-name>" amussis tools --include="*.py"  # text audit per row
```

Internal-loads split is derived in the same run's post-pass (load-context
`Name` counts per defining module); see "Internal-use split" above.

