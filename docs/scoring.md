# How Scoring Works

Amussis computes a **health score** from 0 to 100 that measures the overall quality of your codebase. A score of 100 means no scored mechanical issues and no penalties from scored subjective dimensions; lower scores reflect detected problems weighted by their severity and certainty. Review-imported issues are tracked work items and may remain open even when the scored dimensions are clean.

## Two pools: mechanical and subjective

The overall health score blends two independent pools of dimensions:

| Pool | Budget | Source |
|------|--------|--------|
| **Mechanical** | 25% | Automated detectors (code smells, duplication, security, etc.) |
| **Subjective** | 75% | AI code review assessments (architecture, elegance, contracts, etc.) |

25/75 is a **budget**, not a fixed split. A pool only spends its budget when it has
something measured to say, and the subjective pool only spends in proportion
to how much of its configured weight was actually assessed, so the split a
given project actually gets is one of these cases:

- **No subjective assessment yet** -- `amussis review` has not imported a score
  for any subjective dimension: the score is **100% mechanical**. The empty 75%
  is never back-filled with a default, so an unreviewed project is neither
  flattered nor punished by a review it has not run.
- **No mechanical weight left to spend** -- every mechanical dimension carries
  zero effective weight (no checks ran in any of them): the score is
  **100% subjective**.
- **Partial subjective assessment** -- only some dimensions carry a verdict.
  The subjective share is scaled by the assessed share of the configured
  weight: `subjective_fraction = 0.75 * assessed_weight / total_configured_weight`
  (the configured weights below sum to 123), and the remainder renormalizes
  to the mechanical pool. Reviewing one weight-2.0 dimension at 0 therefore
  moves the headline by about a point, not by the full 75 points it used to
  cost; assessing every dimension restores the full **25% mechanical + 75%
  subjective** budget exactly.
- **Both pools fully measured** -- all twenty subjective dimensions assessed:
  the configured **25% mechanical + 75% subjective** budget applies.

The score surfaces print the split that was applied, not the budget: the scan
report's `Score recipe` line reads `100% mechanical`, `100% subjective`, or the
scaled percentages (for example `99% mechanical + 1% subjective` after a
single low-weight review; the display rounds to whole percent) depending on
which case the state is in. Only
a state with no dimension scores at all falls back to printing the configured
budget, because there is no measured split to report.

Within each pool, dimensions are averaged using their own configured weights (see
below), each scaled by how much evidence backs it. A dimension where no checks ran
contributes nothing to its pool: a persisted dimension with zero checks is
skipped by the scoring engine, so the `measured_zero` label can only appear on a
health-breakdown row built from a payload that still carries zero checks. A dimension whose
sample size is unknown also receives no effective weight but is marked
`evidence_missing`, never counted as measured evidence or coverage. If every
mechanical weight vanishes, the aggregate keeps its guarded 100 fallback *with the
missing-evidence status on the record*; that is an explicit unknown/empty-pool
fallback, not complete evidence coverage and not the same as a measured clean zero.
Within the subjective pool, weights apply **among assessed dimensions**: the
pool average renormalizes over the dimensions that carry a verdict, so one
assessed dimension is 100% of its pool average — but under the coverage
scaling above it commands only its share of the headline, which is what keeps
a single "nudge" dimension from claiming the whole subjective budget.

## Mechanical dimensions

Mechanical dimensions are scored by automated detectors. Each detector counts a **potential** (total checks performed) and **failures** (issues found) in its own unit. Score each detector separately, then average the detector rates:

    detector_pass_rate = max(0, (potential - weighted_failures) / potential)
    dimension_score = mean(detector_pass_rate for participating detectors) * 100

This keeps a small detector with many failures visible beside a huge nearly-clean
one. Raw denominators from file-based, check-based, and loc-weighted detectors are
never pooled into one incommensurable ratio. Confidence weights inside each
numerator stay exactly as before: high=1.0, medium/absent=0.7, low=0.3.

All participating detectors vote equally within their dimension. Potential does
**not** weight the mean: weighting it again would pool incompatible denominator
units, which is the defect this formula replaces. For example:

| Detector | Potential | Weighted failures | Pass rate |
| --- | ---: | ---: | ---: |
| Small measurement | 1 | 0 | 100% |
| Large measurement | 10,000 | 2 | 99.98% |
| **Dimension mean** | — | — | **99.99%** |

A detector only participates after it publishes usable evidence (normally a
positive potential); an absent detector is not assigned a fictitious 100. The
downside of equal votes is explicit: a thin detector can matter as much as a
large one, and adding or removing a participating detector changes the mean
without any source edit. That is a change in measurement membership, not evidence
that the same code improved or regressed.

This is a normalized detector pass rate, **not a defect-density measure** and not
a global findings-per-file or findings-per-KLOC count. One finding affects its
detector's rate once (with its confidence weight); there is no additional
product-wide penalty per finding. Large nearly-clean pass rates can therefore
coexist with many open issues. The strict target is a participation-sensitive
quality signal, not cross-project defect-density comparability; use open counts
and detector detail alongside it. Deriving a defect-density or severity model
requires separate evidence rather than silently restoring pooled denominators.

Because of that saturation, reaching the strict target is not by itself a stop
signal. The stop gate pairs it with `blocking_open`: open, unsuppressed work
items that are tier 4 or come from the `security` detector, excluding detectors
that are scoring-excluded. A met target with `blocking_open > 0` reports a
warning, and the remaining blockers must be resolved (or explicitly
skipped/wontfix) before stopping.

Detectors are grouped into dimensions based on what they measure:

| Dimension | Pool weight | Detectors |
|-----------|-------------|-----------|
| **File health** | 2.0 | structural |
| **Code quality** | 1.0 | unused, logs, exports, smells, orphaned, flat_dirs, naming, single_use, coupling, facade, props, react, nextjs, next_lint, patterns, dict_keys, deprecated, stale_exclude, clippy_warning, cargo_error, rust_import_hygiene, rust_feature_hygiene, rust_api_convention, rust_error_boundary, rust_future_proofing, rust_async_locking, rust_drop_safety, rust_unsafe_api, global_mutable_config, private_imports, layer_violation, responsibility_cohesion, satd |
| **Duplication** | 1.0 | dupes, boilerplate_duplication |
| **Test health** | 1.0 | test_coverage, rustdoc_warning, rust_doctest, rust_thread_safety |
| **Security** | 1.0 | cycles, security |

**Note:** Not every detector listed above will fire in every project. Detectors are language-specific -- Rust detectors only run on Rust codebases, React/Next.js detectors only on TypeScript projects with those frameworks, etc. Only detectors with a non-zero potential (i.e., they found something to check) contribute to a dimension's score. The one exception is a detector that reports findings but publishes no potential: instead of contributing nothing, it is scored against a synthesized denominator (see "When a detector reports findings but no denominator" below).

### Measured evidence and provenance

Each language's persisted potential has a **complete headline** and a separate
**scoped** slot. A complete headline records a confirmed full-scope measurement:
`{value, unit, scope, scan, complete: true}`. The scoped slot records the latest
narrowed or unconfirmed measurement; it never replaces a complete headline and
never qualifies as full coverage. Legacy integer potentials migrate as incomplete
data, so old denominators are not grandfathered as complete coverage.

`amussis status --json` exposes this as `score_evidence`: `measured_checks` sums only
eligible complete headlines, while `coverage` is the proportion of declared
detectors with complete headlines. Partial, scoped, and unconfirmed measurements
do not increase coverage; absent declaration data leaves coverage `null` (`n/a`
when displayed). A complete measured-zero detector does count as measured
coverage. `by_language`, `measured_detectors`, and `incomplete_detectors` make the
qualification inspectable without interpreting the headline score as provenance.

### Sample dampening

Each mechanical dimension's weight is scaled by its evidence volume:
`effective_weight = configured_weight × min(1, checks / 200)`. A dimension
with 50 checks carries 25% of its configured weight; one with 200 or more
carries all of it.

The pool average is then renormalized by the sum of effective weights
(`sum(score × effective_weight) / sum(effective_weight)`), so a factor shared
by every dimension cancels. Two consequences matter on small projects:

- When every dimension in a pool is below 200 checks, the `checks / 200`
  factor is common to all of them and cancels exactly: relative influence is
  `configured_weight × checks`, not `configured_weight`. A 34-check dimension
  and a 68-check dimension with configured weights 2.0 and 1.0 contribute
  equally, because 2.0 × 34 = 1.0 × 68.
- A pool with a single dimension always gives it a 100% share, so dampening
  does not reduce that dimension's influence at all. With no subjective
  assessment the headline is simply its score.

Dampening does change the balance once the floor stops binding for some
dimensions: a dimension at 200+ checks keeps its full configured weight while
a thinner one is scaled down. It also gives a zero-check dimension
(`measured_zero`) and a missing-evidence dimension (`evidence_missing`) no
effective weight at all. It does not preserve configured weights among
dimensions that are all below the floor, and it does not bound the influence
of a single thin dimension.

## Subjective dimensions

Subjective dimensions come from AI code review (`amussis review`). Each dimension receives a score from 0 to 100 based on the reviewer's assessment.

The subjective dimensions and their weights within the subjective pool:

| Dimension | Weight |
|-----------|--------|
| High elegance | 22.0 |
| Mid elegance | 22.0 |
| Low elegance | 12.0 |
| Contracts | 12.0 |
| Type safety | 12.0 |
| Design coherence | 10.0 |
| Abstraction fit | 8.0 |
| Logic clarity | 6.0 |
| Structure nav | 5.0 |
| Error consistency | 3.0 |
| Naming quality | 2.0 |
| AI generated debt | 1.0 |
| Cross-module arch | 1.0 |
| Init coupling | 1.0 |
| Convention drift | 1.0 |
| Dep health | 1.0 |
| Test strategy | 1.0 |
| API coherence | 1.0 |
| Auth consistency | 1.0 |
| Stale migration | 1.0 |

Elegance, contracts, and type safety dominate because they reflect architectural quality and correctness. Naming quality and AI-generated debt are low-weight nudges for polish.

These are the framework defaults. A language can also carry **custom review dimensions** -- defined entirely in data, with no code changes. Once defined, a custom dimension flows through review prepare, assessment import, and scoring exactly like a built-in one, and the plan's health table lists it. The scorecard image is a fixed-size table, so a custom dimension appears there only if the row budget allows.

### Custom review dimensions

Dimension definitions are layered in order from three sources per language:

1. The shared base file `amussis/languages/_framework/review_data/dimensions.json`.
2. An optional per-language overlay `amussis/languages/<lang>/review_data/dimensions.override.json` (for example `amussis/languages/python/review_data/dimensions.override.json`), shipped with the amussis package.
3. An optional **operator-pinned project-local overlay** at `<project>/.amussis/dimensions.json`.

Project-local overlays use the same adversarial trust model as `amussis plugins trust` so a scanned repository can never self-approve custom scoring dimensions. An unpinned `.amussis/dimensions.json` is skipped with a warning until the operator pins its exact bytes by SHA-256 in the out-of-tree operator config (`trusted_dimension_overlays`):

```bash
amussis review --trust-dimensions .amussis/dimensions.json
```

If `.amussis/dimensions.json` is edited after pinning, its digest no longer matches and Amussis skips it with a warning until you review the change and re-pin it. Symlinks escaping the project root and in-tree operator configs are refused. To revoke trust, run:

```bash
amussis review --untrust-dimensions .amussis/dimensions.json
```

Both package-level and project-local overlays use the same JSON schema to define custom dimensions:

```json
{
  "default_dimensions_append": ["house_style"],
  "dimension_prompts": {
    "house_style": {
      "description": "House style: naming conventions and module boundaries this project requires.",
      "look_for": [
        "Modules that mix domain logic with framework glue",
        "Names that disagree with the project glossary"
      ],
      "skip": [
        "Third-party packages and generated code"
      ],
      "meta": {
        "display_name": "House style",
        "weight": 4.0
      }
    }
  }
}
```

Rules:

- `default_dimensions_append` adds names to the language's scored dimension list. Every listed dimension must have a prompt entry.
- Prompt entries are merged by name under any non-empty key. Names are unrestricted in meaning -- there is no `custom_*` convention to follow -- but they must be written in canonical form: lowercase words joined by underscores (`house_style`, not `House-Style` or `House Style`). A name whose canonical form differs from itself is rejected when the file loads, with the corrected spelling in the error. The canonical form is what the packet's prompt lookup, the `--dimensions` flag and the import validator all compare against, so requiring it at the source is what keeps those three doors from disagreeing about one dimension.
- The file's shape is validated when it loads. Unknown top-level keys, a prompt entry missing `description`, `look_for`, or `skip`, a listed dimension without a prompt, or a non-canonical dimension name are all rejected.

The overlay supports a few more optional keys:

| Key | Effect |
|-----|--------|
| `default_dimensions` | Replaces the base scored-dimension list |
| `default_dimensions_remove` | Removes names from it |
| `dimension_prompts_remove` | Removes named prompt entries |
| `system_prompt` | Replaces the reviewer system prompt |
| `system_prompt_append` | Appends text to it |

A prompt entry with `"meta": {"enabled_by_default": true}` is added to the scored list on its own, without needing `default_dimensions_append`.

After the dimension is defined, no further wiring is needed -- the same loaded dimension set drives every stage of the review pipeline:

- **Prepare.** `amussis review --prepare` includes the dimension in the default packet and renders its rubric into the packet's `dimension_prompts`; review batches cover it. Explicitly requesting a name the language does not score is refused at the door: `review --prepare --dimensions <unknown>` exits 2 with a message naming the invalid dimension and the valid set.
- **Import.** `amussis review --import` accepts assessments keyed by the custom dimension's name. Assessments for names outside the language's scored set are refused (exit 2) -- nothing is stored that the score would silently ignore. A packet prepared before the dimension was removed still carries that dimension's batches; regenerate the packet with `amussis review --prepare` after changing the dimension set.
- **Scoring.** The subjective pool whitelists against the same set, so the assessment is counted in the subjective pool -- at the pool's share of the split actually in effect, which is 75% only when both pools carry measurements.
- **Scorecard.** The dimension is listed in the plan's health table. The scorecard image holds at most 20 rows and ranks the built-in dimensions first, so once that cap binds a custom dimension competes for the leftover slots -- and there the healthiest rows are dropped first. A well-scored custom dimension is therefore dropped in favour of a lower-scoring built-in, while a low-scoring one keeps its row. Its label is `meta.display_name` when given and the title-cased dimension name otherwise.

By default a custom dimension carries a pool weight of **1.0**; set `meta.weight` in its prompt entry to change that. Both `meta.display_name` and `meta.weight` take effect once the scan has identified the project's language: scoring resolves the language from the majority language of the persisted findings, while scorecard display resolves `scan_history` first, then a lone `lang_capabilities` key, then the same issue majority. With no language resolved, the dimension still uses the loaded prompt metadata's `weight`, but its label falls back to the title-cased dimension name because the language-aware metadata merge is what carries `meta.display_name`.

## How confidence affects scoring

Each detected issue has a confidence level that determines how heavily it counts as a failure:

| Confidence | Weight |
|------------|--------|
| High | 1.0 |
| Medium | 0.7 |
| Low | 0.3 |

A low-confidence issue pulls the score down only 30% as much as a high-confidence one. This means uncertain detections have a lighter touch on your score.

One exception: `test_coverage`, the only loc-weighted detector, charges each
finding its file's loc weight (capped per file) instead of a confidence
weight, so confidence does not fold into its charge — a low-confidence
coverage gap on a weight-10 file counts the same as a high-confidence one.
The charge unit is loc because that is the unit its potential is counted in;
confidence would make the numerator's unit differ from the denominator's.

## When a detector cannot run

A detector that cannot produce a report is **unknown**, not clean. The scan
records reduced coverage with the failure reason and a remediation instead of
fabricating a pass rate. If nothing was measured, the detector publishes no
denominator; if only an optional supplement failed, the measurements that did
run keep their denominator and the coverage record names the missing rule
families.

Reduced coverage cannot corroborate absence: it does not auto-resolve an open
finding, verify a manual resolution, or apply a detector semantic correction.
Direct facts still stand on their own -- a deleted file, an operator-attested
exclusion, or a zone policy that skips the detector can resolve a finding even
when another detector ran with reduced coverage.

For Python, `unused` needs either ruff or pyflakes. Install one with
`pip install ruff` or `pip install pyflakes` and rerun the scan. Ruff also
supplies supplemental smell rules; when that run is refused, Amussis reports
the reduced `smells` coverage while retaining the custom smell results.

## Detector coverage evidence

The machine-readable counterpart of that reduction is persisted at
`state["scan_coverage"][<language>]` and copied into the scan's `query.json` as
`scan_coverage`:

| Key | Meaning |
|-----|---------|
| `detectors` | Canonical coverage map keyed by registered detector id: one merged record per detector, `full` or `reduced`. |
| `warnings` | Exactly one copy of every `reduced` record in `detectors`; no `full` record and no stale, duplicate, or orphan entry. |
| `status`, `confidence` | Scan-level ledger roll-up: `reduced` when any detector is reduced, carrying the lowest reduced confidence; `full` with `1.0` otherwise. |

`scan_coverage.detectors` is canonical, and `scan_coverage.warnings` is a
projection of it, not an independently maintained list. Each warning is the
same record as its `scan_coverage.detectors` counterpart, field for field, not
a summary of it. A warning whose detector has no matching reduced entry is a
projection defect, not additional evidence.

The ledger roll-up is deliberately conservative: it remains the lowest reduced
detector confidence and is separate from the document's weighted
`score_confidence` aggregate.

`score_confidence` uses configured weights. Scoring gives every participating
detector an equal vote inside a dimension, so a detector's configured weight
is its dimension's configured weight split evenly across the detectors
participating in that dimension for the scan (`File health` carries 2.0 across
its one detector; the other mechanical dimensions carry 1.0 across theirs, so
a language-subset dimension still assigns its full configured weight to its
participating detectors). The denominator is the measured-or-declared weight:
fresh dimension rows, declared detector ids, potentials, and active ledger
records. The synthetic `subjective_assessment` entry is excluded from this
mechanical weight-share denominator. A detector
counts as reduced when its record is reduced or its confidence is below 1.0;
its whole configured weight then counts against the measured side. The
aggregate is `1 - reduced_weight / total_weight`, while each per-detector
confidence remains unchanged for detail. A dimension with one reduced
detector retains that detector's confidence in its dimension annotation.

If all measured weight is reduced, the aggregate is `0.0`. When
`reduced_weight <= 0` (for example only zero-weight scoring-excluded detectors
are reduced), the payload stays `full`/`1.0` instead of reporting `reduced`; a
sparse legacy/non-canonical dimension payload without a configured weight
context retains the previous detector-minimum as the documented unknown
fallback. An empty ledger with no reduction remains `full`/`1.0`.

For example, with File health 2.0, Security 1.0, Duplication 1.0, and Code
quality 1.0 in the measured set, one of two Security detectors being reduced
contributes `0.5` reduced weight out of `5.0`, so confidence is `0.9`, not the
reduced detector's lower individual confidence. Weighted `score_confidence`
detector entries carry `weight` and `weight_share`, the latter being the
detector's configured share of the total measured-or-declared weight; when
present, the integrity block names up to three reduced detectors with that
share, and every reduced detector keeps its own warning line (without the
share). Canonical `scan_coverage` records are not rewritten.

When one detector loses coverage more than once in a scan, the losses merge into
that detector's single record: `status` stays `reduced`, `confidence` is the
lowest seen, and every non-empty explanatory field is retained. The detector's
one warning is replaced with the merged record; repeated losses never append a
second warning. A detector that ran in full appears only in `detectors`.

Shipped phases record registered detector ids, never their display labels, and a
phase declares the ids it can emit through optional, additive `detector_ids`
phase metadata. When a shipped phase raises, each declared id is recorded as reduced,
so a successful run elsewhere in the same scan cannot confirm that the detector's
findings disappeared; human failure output still names the phase label and the
exception, once per failed phase. A custom phase that omits the metadata keeps
the legacy fallback that records its label, so existing third-party phases keep
loading.

An unavailable external tool is the same kind of gap. A jscpd run that produces
no report records reduced `boilerplate_duplication` coverage with confidence
`0.0`, tool `jscpd`, reason `jscpd_unavailable`, and no potential, and persists
one matching warning. A completed jscpd run, even one that finds no duplicates,
stays `full`.

`status` preserves that evidence in its machine-readable outputs. For an
unscoped plain terminal command, `query.json` carries the persisted
`scan_coverage` and `score_confidence` mappings unchanged. When an explicit
`status --lang LANG` narrows a multi-language state, it slices `scan_coverage`
and recomputes `score_confidence` from that language's evidence; single-language
and unattributed state keep the whole-state view. The plain, explicit-`--lang`,
and by-language `status --json` envelopes carry the same keys, with each
by-language row carrying its own language's evidence, so a consumer reads one
shape without branching. Plain terminal status prints reduced-coverage caveats
beside scan completeness, naming the reduced languages and detectors; a fully
covered state stays quiet.

The record fields are `detector`, `status`, `confidence`, `summary`, `impact`,
`remediation`, `tool`, and `reason`.

This channel reports measurement coverage only. It changes no scoring weight
or pass-rate formula; the aggregate confidence is a disclosure about
coverage, not a score input, and it corrects the inputs the existing policy
reads.

A detector whose coverage is honestly reduced can no longer auto-resolve an open
finding by absence, so that finding keeps counting. That is a coverage-truth
repair, not a scoring-policy change. Reduced coverage still cannot corroborate
absence (see "When a detector cannot run").

## First-scan headlines

On a first scan, the headline reads `N open issues; M dimensions affected`,
where `N` is the scan's open-issue count and `M` is the number of distinct
issue-bearing dimensions. The dimension set is derived from the scoped open
issues themselves: a detector with a scoring dimension contributes that
dimension, and a `review` or `concerns` finding contributes the detail dimension
it names, so review findings count as affected dimensions instead of being
folded into a mechanical total. Only open, non-suppressed issues inside the scan
path count. The count is not the length of the capped lowest-score list, so an
unassessed subjective placeholder cannot inflate it. With no open issues the
headline omits the dimension clause; one dimension reads in the singular.

## Lenient, strict, verified, and objective scoring

Amussis tracks four score channels:

- **Lenient (default):** `open`, `deferred`, `triaged_out`, and `quarantined` issues count as failures. Issues you mark as `wontfix`, `fixed`, `false_positive`, or `auto_resolved` do not penalize the score.
- **Strict:** `wontfix` issues also count as failures, in addition to everything in lenient -- so do `auto_resolved`, `fixed`, and `false_positive` unless the scan established that resolution directly. This reveals the "true debt" you have accepted: a self-reported fix is not independent evidence.
- **Verified:** applies exactly the same predicate as strict today -- the same failure-status set and the same two evidence exemptions (`is_failure` in `amussis/engine/_scoring/policy/core.py` reads the record's status and resolution evidence, not which of the two modes selected it), so a fresh computation of both channels produces the same number. It is a separate persisted channel (`verified_strict_score` in the four-score snapshot, capped by the strict aggregate), so a cached or carried value can read differently until the next full recomputation. Both fields are retained because they are independently persisted and reported by `status`, `scan`, `resolve` and `suppress`; collapsing them is a state-schema and product change, not a scoring fix. A repeated detection of a disputed finding does not certify that it was a false positive.
- **Objective:** the mechanical detectors only, with no subjective review component.

A durable plan-level false-positive disposition controls whether the canonical
item is served by triage; it is not rewritten by the next matching detection
and never aliases that detection into proof of resolution. Consequently the
triage projection can omit the item while strict still charges its unsupported
resolution. That divergence is intentional: a caller-attested exclusion or a
correction to the detector addresses a genuinely spurious finding, whereas
self-labelling a still-reported finding `false_positive` is not independent
evidence that its detector stopped finding it.

A `fixed` or `false_positive` record stops counting against strict and verified only after a scan whose scope covered the file ran the detector and did not re-report the finding. The unit of evidence is the detector over the scan scope that contains the path -- the merge does not, by itself, prove the file was read, which is why a detector the repository's own tool configuration silences corroborates nothing meaningful. The merge records ordinary corroboration as `resolution_kind: scan_corroborated` together with `resolution_attestation.scan_verified: true`. There is one other way the flag is set: a full scan that re-reports a finding as a detector semantic correction (the detector itself now says the finding was wrong) stamps `scan_verified: true` with `resolution_kind` left null, because there is no absence to name, and records `resolution_attestation.kind: detector_semantic_correction` with the rule and evidence. That `kind` is how to tell the two apart in a state file: `scan_corroborated` means the detector ran and stayed silent, `detector_semantic_correction` means it spoke. A resolution observed by a narrowed scan (`amussis scan --path src/core`) that never looked at the file is stamped `scan_out_of_scope` instead: the item is still accounted for and leaves the active queue, but it is not evidence and earns nothing. That distinction is the point -- otherwise one `--path` run would certify every disposition whose file happened to live outside the directory it read, and the channel named "verified" would be the easiest one to launder.

`auto_resolved` means a finding stopped appearing without anyone attesting a fix, and strict refuses to take that on trust. Five resolutions are not inferences: the merge checked each one against a fact it can see, and none of them leaves anything a person could fix and attest, so they do not count against strict. The merge stamps the fact on the finding as `resolution_kind`:

| `resolution_kind` | What the scan checked | How a reader produces it |
|-------------------|-----------------------|--------------------------|
| `file_deleted` | The file named in the finding is gone from the tree. | Delete the file the finding pointed at. |
| `zone_policy` | The policy for the file's zone now skips that detector, so the finding can never be reported for that file again. | Two ways. Move the file so its path classifies into such a zone -- `classify_file` maps `/vendor/`, `/third_party/`, `/vendored/`, `/generated/`, `/__generated__/`, `/tests/`, `/test/`, `/fixtures/`, `/scripts/` and `/bin/`, and defaults to `production`, so a plain `git mv` needs no attestation. Or record an override: `amussis zone set <file> <zone> --attest "Generated model file confirmed non-maintained"`, which writes an operator decision for the current resolved project root, so the same relative path in another repository is unaffected. Every zone whose policy removes findings (`zone_removes_findings`: it skips a detector or leaves the denominator) takes the same judgment attestation `suppress` does -- which leaves `production` as the only value that lands ungated. Either way the zone map is rebuilt by the next scan, and the record is stamped then, not when the command runs. |
| `excluded` | The file matches an operator-attested exclusion, so no future scan will ever see it. | `amussis exclude <pattern> --attest "Vendored dependency excluded from scoring"` -- it takes the same attestation `suppress` does and is recorded in the operator config, so it applies to every project that user scans. The pattern is a scan-time fact: the exemption lands on the next scan, when the merge re-measures those records. |
| `scan_absent` | The finding's detector ran over the scan scope that covers the file and no longer reports the finding. | Fix the underlying code and rescan: when a confirmed detector's output no longer contains the finding, the merge stamps `scan_absent`. A detector that failed or was skipped proves nothing and stamps nothing. |
| `lang_absent` | No source files of the finding's language remain under the scan path (the language's file finder finds nothing), so no detector will ever run for it again. | Delete the last source file of the language and rescan: the scan's absent-language sweep stamps `lang_absent`. |

One caveat about what a kind proves. `file_deleted` is a fact about the tree. `zone_policy` is a fact about the zone map, which lives in the operator config — `zone_overrides` is operator-scoped, so the repository's copy is discarded at load. The value is project-scoped: `zone set` stores the current resolved project root, and scan/review receive only that project's bucket over any explicit global entries. Legacy flat entries remain global and are labelled by `zone show` until the operator moves one with `zone adopt` or removes it with `zone clear --global`. A `zone_policy` record therefore implies an operator act: `amussis zone set` or a pre-existing global override. The scan records what it saw; the override records who decided it.

All five are stamped only on findings that were still `open` when the scan re-measured them. A `wontfix`, `fixed`, or `false_positive` record on a deleted, rezoned, or excluded file keeps exactly the status the person gave it, and is charged by that status, not by the file's fate.

A one-off `--exclude <pattern>` on the scan itself is not in this table. It drops the file from that scan's discovery scope, and the merge still retires the findings it strands -- nobody can act on a file the scan no longer reads -- but it stamps them `scan_excluded`, not `excluded`: the flag attests nothing about the findings behind the pattern, so those records leave the active queue and still count against strict. The stamp is not final -- when the operator records the same exclusion with `amussis exclude`, the next merge promotes the stranded records to the verified `excluded` kind, and strict stops charging them. `scan_excluded` is another value the merge writes, not a verified kind.

An `auto_resolved` finding with no verified kind still counts in strict. Legacy
integer potentials are treated as incomplete evidence rather than migrated into
complete headlines; they are never grandfathered as full coverage. Records
resolved before `scan_absent` existed carry `resolution_kind: null` only until
the next merge backfills the kind their note describes, and a disappearance no
confirmed detector vouched for is never auto-resolved at all -- the finding
stays `open` instead. The exemption is per-kind, not per-status -- it accepts exactly the five values above and no others, and it never reaches an `open`, `wontfix`, `deferred`, or `triaged_out` finding whatever its kind. So the exemption follows evidence, not a label: the five kinds are stamped by the scan's merge and by nothing else, and no disposition a person records earns one. In exchange, deleting dead code, rezoning it, excluding it, or fixing it so a confirmed detector stops reporting it no longer costs strict points that nothing could ever recover -- which is what the exemption exists for.

This is a rule about detector findings. A subjective dimension's score is the reviewer's assessment, and the failing count printed beside it is disclosure rather than a scored failure sum.

The gap between lenient and strict scores shows how much technical debt you are carrying via `wontfix` decisions.

## Zone filtering

Not all files are scored equally. Files are classified into zones, and most non-production zones are excluded from the health score:

- **Production** and **script** zones: scored
- **Test**, **config**, **generated**, and **vendor** zones: excluded from scoring

Issues in your test files, generated code, or vendored dependencies do not drag down your health score.

## Test coverage evidence

`test_coverage` is a static mapping, not a test-execution measurement. It maps test files to production files by imports and naming; amussis never runs your tests. For `scan --path <subdir>`, evidence can also come from the language's external test directories at the project root and from `test_roots` globs outside the scan path.

The coverage phase reports how many external test files were considered. This is a discovery count, not a count of files that mapped to a module or of modules that received credit. The count is persisted as `state["scan_coverage"][<language>]["external_test_file_count"]` and included in scan `query.json`; it does not reduce coverage confidence.

Python's literal dynamic imports and supported parametrized rows can also
provide bounded evidence, resolved through the same import pipeline. Calls in
an `if` branch with a provably false literal condition, and test definitions
in such a branch, do not mint coverage credit. This is not call-graph
reachability analysis: a function with no caller in the same file remains
eligible because a test harness or other external caller may invoke it.


## File-based detectors

Some detectors (smells, dict_keys, test_coverage, security, concerns, review, nextjs, next_lint) use file-based scoring. Instead of counting individual issues against a raw potential, failures are capped per file so that a single problematic file cannot overwhelm the score. A file with 1-2 issues contributes up to 1.0 failure units, 3-5 issues up to 1.5, and 6+ issues up to 2.0.

## When a detector reports findings but no denominator

A detector publishes two numbers: how many checks it ran (its **potential**) and the findings those checks produced. The score divides weighted failures by the potential, so a detector that reports findings but publishes no potential -- or publishes zero -- would contribute nothing: it is skipped, its failures disappear, and the score rises. Instead of dropping it, the score substitutes a denominator and records that it did.

A published potential always wins. Synthesis runs only for a detector whose own number is missing or zero, so a real measurement is never overwritten by a stand-in.

The substitute is a lower bound on the checks that ran, counted in the detector's own unit:

| The detector | Synthesized denominator |
|--------------|-------------------------|
| check-based | one unit per counted finding |
| file-based | the number of distinct files carrying a counted finding -- never a raw finding count, because that numerator is capped per file |
| loc-weighted file-based (`test_coverage`) | the sum of those files' loc weights -- one weight per file, rounded to a whole unit -- the unit that numerator is charged in. If every counted finding charges zero the detector abstains: it stays unscored rather than being handed a denominator that could only fabricate a pass rate |

Because the checks that ran are never fewer than the findings they produced, the pass rate that comes out can only sit below the true one: it is pessimistic, never flattering. It is not automatically 0% -- the numerator is confidence-weighted (1.0 high, 0.7 medium and the same for an absent confidence, 0.3 low), so N findings of weight w score `1 - mean(w)`: 0% only when every finding is high-confidence. The guarantee that holds for every class is the one that matters: a detector with counted findings can never report a perfect 100.

"Counted finding" is the same test the numerator uses. The finding has to fail in lenient, strict, or verified-strict mode -- so an `auto_resolved` finding carrying one of the verified kinds above is not counted, and neither is a scan-corroborated `fixed` (which passes verified) -- it must sit in a zone that detector scores, and its detector must not be one of the deliberately-unscored ones. Suppression removes a finding only from lenient; strict and verified still charge it until the scan establishes a resolution. An unverified `fixed`/`false_positive` *is* counted, including when suppressed: it is exactly the unattested debt the verified channel charges, so a detector whose only findings are unverified manual resolutions still gets a denominator and verified can never read a perfect 100 over it. (The denominator *unit* is unchanged — findings, files, or loc weight of the counted records.)

### Partial and unconfirmed scans cannot replace a complete denominator

A scan of a subdirectory (`scan --path <subdir>`) refreshes its scope, while the
headline continues scoring the full known inventory against the last complete
measurement. A partial result is kept separately in `scoped` with its own value,
unit, scope, and timestamp; it never replaces a complete headline or manufactures
a denominator by taking a maximum. Repeating narrowed scans cannot inflate the
expanded state into a claim that the whole project was measured.

The same containment applies when a full run publishes a potential but the
detector is unconfirmed: that result is scoped evidence, not a complete headline.
With no complete headline, the detector follows the degraded/synthesized policy;
with a prior complete headline, that headline remains eligible until a later
confirmed full run replaces it. Denominator age is explicit in the `scan` field.

What the reader sees is the `Score Integrity` block the scan report prints (`show_post_scan_analysis` -> `show_score_integrity`; `status` does not print it): a warning naming up to three of the affected detectors ("N detectors reported findings without a scan denominator", with "+K more" past three) and a dim line saying their scores use a synthesized denominator and should be treated as a lower bound. The same fact is persisted as `state["scoring_integrity"]`:

    {"degraded": true,
     "unscored_detectors": {"dupes": 1},
     "reason": "detector reported findings without a scan denominator"}

`unscored_detectors` maps each synthesized detector to the denominator it was given. `degraded` is false on a scan that needed no substitution, and a scan that measures nothing at all resets the record, so the warning cannot outlive the scan that caused it.

## What the score does NOT measure

- The health score does not measure feature completeness, performance, or user experience.
- Scores from different codebases are not directly comparable. A score of 85 on a 500-file project means something different than 85 on a 50-file project.
- The score is a tracking tool for improvement over time, not an absolute quality rating.
