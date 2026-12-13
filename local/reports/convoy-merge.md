# Convoy — scan-merge correctness (state reconciliation)

Scope: `engine/_state/merge.py`, `merge_issues.py`, `filtering.py` (IgnoreSet/upsert
input), `resolution.py`, `scope.py`, `contracts/issues.py`, consumers in
`_scoring/policy/core.py` + `attribution_diff.py`. Invariants: ARCHITECTURE §6
("upserts … holds disappearances behind the suspect guard … Scoping is by
`lang` + `scan_path`") and the precedence contract in `verify_disappeared`'s
docstring (`merge_issues.py:379`): **operator disposition > tree evidence >
absence inference**; `scan_absent`/corroboration require a *confirmed* detector.

## HIGH

### M2. Attested manual `fixed` downgrades verified `auto_resolved`; `reattribute_auto_resolved` is a dead parameter
`resolution.py:129,170-253`; caller `app/commands/resolve/apply.py:187,202`.
`resolve_issues` accepts `reattribute_auto_resolved` (callers pass `True` for
attested FIXED) but `_resolve_matches` never reads it, and unconditionally writes
`resolution_kind=None` (:253) + `scan_verified=False`. Precedence inversion:
a `file_deleted`/`scan_absent`-verified record (strict-exempt) that the operator
attests as `fixed` becomes *unverified* fixed ⇒ verified_strict now charges it
(`policy/core.py:205-212`) until some later full scan re-corroborates — which a
narrowed or import scan may never do. The operator disposition, highest in the
precedence chain, strictly worsens the score honesty state. The parameter's
existence shows the intended transfer (preserve verified kind/evidence on
reattribution) was designed but not implemented — clean-cutover violation either way.

## MEDIUM-HIGH

### M1. Clean-zero carryover has no liveness check — deregistered detectors and label-fallback crash records confirmed once
`merge.py:280-299`, `merge_issues.py:114-120,576-583`.
Scope note: the crash path is **covered by design**. `_run_phases`
(`engine/scan.py:144-158`) catches phase exceptions at the isolation boundary and
`record_phase_failure` synchronously writes `reduced` coverage per declared
detector id (`shared_phases_helpers.py:505-556`), which feeds
`unconfirmed_detectors` and the carryover skip (`merge.py:294`). Missing-key
clean-zero ⇒ `scan_absent` is pinned intended behaviour (ScanQual-D1/D3;
`test_clean_zero_auto_resolve.py:39`). Two residuals survive that design:
(a) **Label fallback**: a phase omitting `detector_ids` metadata records its crash
under its phase label (`_phase_detector_ids(...) or (label,)`, :543). If the
label ≠ the registered detector id, the reduced set carries the label, the
carryover check `detector in unconfirmed_detectors` (:294) misses the real id,
and the crashed detector is confirmed ⇒ absent findings stamped VERIFIED
`scan_absent` (:576-583). [INFERENCE: prevalence depends on how many phases omit
metadata; mechanism is in the code.]
(b) **Deregistered/deselected detectors**: a detector removed from the phase set
between scans runs no phase, writes no coverage and no reduced record, yet the
carryover adds every previous-`potentials[lang]` key to `ran_detectors` —
max-preserved across partial scans, no freshness bound — confirming it for one
merge before the wholesale replace drops its denominator. Same shape via direct
`merge_scan` callers supplying no unconfirmed set (default off, pinned at
`test_reduced_coverage_merge.py:251` for review doors; the `import_merge` gate
at `merge.py:283` covers the import path, not arbitrary callers).
Fix direction: intersect carryover with current-scan evidence (declared phase
ids / full-status coverage records) so missing-key clean-zero still resolves for
detectors demonstrably in this scan's phase set — do not abolish carryover; the
pinned tests are the contract.

### M3. `--force-resolve` clears the suspect wall but not the confirmed gate — scan help text overpromises
`merge_issues.py:96-97` (force ⇒ no transient suspects) vs `:527-531,576`
(OPEN `scan_absent` and non-open corroboration both still require
`detector ∈ confirmed_detectors`). Scan help: "Bypass suspect-detector
protection (use when a detector legitimately went to 0)"
(`cli_support/parser_groups.py:124`).
Pinned design: force must **not** override reduced coverage
(`test_force_resolve_does_not_override_reduced_coverage`,
`test_reduced_coverage_merge.py:209`) — that arm is correct and is not reported
as a defect. Force likewise must not invent absent-evidence for a detector with
no run evidence at all (clean-zero under `--skip-slow`: carryover gated off by
`merge.py:282`, detector ∉ confirmed, findings stay open) — consistent with the
pinned "force does not invent evidence" stance.
Residual defect is narrower and is a contract/expectations gap: the purpose
named in the help text ("detector legitimately went to 0") is exactly the
clean-zero-with-missing-key case, which resolves *without* the flag whenever
slow phases ran (M1 carryover), and the flag is inert precisely in the
no-evidence case its text names. The flag's only live effect on the scan path
is lifting the transient suspect wall for detectors already in `confirmed`
(via potentials key or this scan's findings) — a much narrower action than the
text states. Either narrow the help text to the confirmed-only semantics, or
make force admit clean-zero detectors with zero findings *and no reduced
record* into confirmed (without touching the reduced-coverage pin).
Taxonomy asymmetry, flagged to confirm rather than asserted as a violation:
the `zone_policy` stamp (`merge_issues.py:568-575`) is reached for unconfirmed
detectors (diff-suspect subtraction, `merge.py:307`), whereas `scan_absent`
requires confirmed membership. `zone_policy` is a deterministic lookup on the
filesystem-built zone map — tree evidence in the documented precedence, like
`file_deleted` — so this asymmetry is defensible; it is recorded here only so
the taxonomy decision is explicit: VERIFIED `zone_policy` can be stamped by a
scan whose detector never examined the file.

## MEDIUM

### M4. `scan_excluded` chain gaps: stamps don't clear suppression/attestation; force-resolve second guard stamps import-only OPEN records the early guard exempts
`merge_issues.py:339-350,474-481,555-563`.
(a) `_stamp_excluded_resolution` sets only status/kind/note/`resolved_at`. A
suppressed-but-open record (candidate filter includes suppressed OPEN) becomes
`auto_resolved/scan_excluded` with `suppressed=True` retained forever —
`_attest_stranded_scan_exclusions` (:352) flips kind→`excluded` but never clears
suppression either. State is score-neutral today (suppressed excluded upstream)
but the record's lifecycle fields contradict each other.
(b) Precondition: import-origin detectors are seeded suspect
(`find_suspect_detectors:108-112`), so the wall at :524 blocks corroboration
for review/import records *before* the second exclusion guard (:557) is ever
reached — that wall, not the guard, is why non-open import records collect no
corroboration on the normal scan path (by design: their disposition belongs to
the import door). The concrete defect is the force path: under
`--force-resolve` the wall is cleared (`merge.py:303` +
`find_suspect_detectors:96-97`); the early stamp correctly exempts import-only
OPEN records (`open_mechanical` False ⇒ `excluded=None`, :474-475, rationale
:470-473), but the second guard recomputes `excluded` unconditionally (:555-556)
and stamps `scan_excluded` on the OPEN import-only record at :558-562 —
directly violating the stated exemption ("a scan-time exclusion must not
auto-resolve user-held review work", :471-472) and breaking the
`scan_excluded → excluded` promotion contract for a record that was never
meant to enter it. Fix: carry the import-only exemption into the second guard
(e.g. skip the OPEN stamp for `is_import_only_work_item` records).

### M5. Scope predicate diverges between merge and scoring; lang-less records fall through every language
`scope.py:34-41` vs `merge_issues.py:533-538`; lang guard `:454`.
`issue_in_scan_scope` counts `file_path == "."` as in-scope for *any* narrowed
`scan_path`; the inline check in `verify_disappeared` has no such clause, so a
`file="."` fixed/fp record is scored in-scope but merge-stamped
`scan_out_of_scope` (kind downgrade + note overwrite via
`_mark_out_of_scope_absence`, :161-193) by the same scan. Precondition: the
:533 branch is reached only past the suspect wall (:524) and the non-open
confirmed gate (:527-531), so for review/import-origin detectors it is latent
unless forced or confirmed; for confirmed mechanical detectors it is live.
Separately, `if lang and previous.get("lang")` (:454) lets lang-less
(legacy/import) records be disappearance-processed by *every* language: the
pre-guard exclusion stamp (:476) and deletion probe (:505) fire for them under
any `lang`, so a TS scan can stamp `scan_excluded` on a record that may be
Python work. §6 promises scoping by lang+scan_path; both predicates deviate,
in opposite directions.

### M6. WONTFIX corroboration is written but invisible; operator note clobbered
`merge_issues.py:133-158,586-598`; candidate set includes WONTFIX.
`_mark_scan_verified` unconditionally sets `scan_verified=True` and overwrites
`note` ("Still absent from scan after manual wontfix"), but stamps
`resolution_kind=scan_corroborated` only for `fixed/false_positive` (:156-157,
`_ATTESTED_STATUSES`). Scoring charges WONTFIX unconditionally in every mode
(`policy/core.py:205-214` — WONTFIX ∉ `ATTESTED_RESOLUTION_STATUSES`), and
attribution's `_transition_target` has no verified split for wontfix. Net effect:
the operator's wontfix rationale is replaced by a boilerplate note, evidence is
recorded verbatim but no consumer can read it as verification — pure information
loss. (Upsert also strips wontfix `scan_verified` at two duplicate sites on
reappearance.)

## LOW-MEDIUM

### M7. Legacy backfill manufactures VERIFIED kinds from free-text notes
`merge_issues.py:269-310` (`_backfill_resolution_kinds`, run on *every* merge,
incl. imports). `auto_resolved` records with `resolution_kind=None` get
`file_deleted`/`zone_policy`/`scan_absent` — all VERIFIED/strict-exempt — purely
by substring match on `note`, with no attestation cross-check. A legacy record
whose operator note merely contains "zone policy now skips" is exempted forever
without any tree/policy evidence in the record.

### M8. Partial-scan potentials only grow; full-scan replace drops clean-zero denominators
`merge_history._merge_scan_inputs` (partial branch: per-detector `max(prev, cur)`,
kept "until a full-scope scan re-measures"); `merge.py:~248-255` derives
`partial_scan` from `scan_path ∉ {"", "."}`. Partial-only workflows accumulate
stale denominators indefinitely (feeds M1). Conversely a full scan wholesale-
replaces `potentials[lang]`, so a clean-zero phase publishing no entry loses its
denominator in the same merge that `scan_absent`-resolves its findings
[INFERENCE: scoring consequence — missing potential handling not traced into
`detector_stats_by_mode`].

### M9. Suspect guard is detector-granular; exemptions are record-granular
`merge_issues.py:108-112` seeds suspects with every detector owning *any*
import-only record; the wall (:524) is keyed by detector. A mixed-origin detector
(`concerns`: confirmed verdicts are import-origin, unconfirmed are scan-origin —
`contracts/issues.py:180-195`) holds its scan-origin records behind the wall
forever, though every other branch (exclusion :474, deletion :508) exempts per
record. Over-protection is safe for honesty but strands scan-origin concern
signals with no resolution path except the import door.

### M10. `apply_semantic_corrections` scope test disagrees with the rest of the merge (latent)
`merge_issues.py:214`: `if scan_path != "."` — `None`/`""` count as *not* full,
while `verify_disappeared:533` and `scope.py:34` treat `None`/`""` as full-scope.
No live trigger today: the only supplier is `workflow_reporting.py:508-510`,
gated to `scan_path_rel == "."`; import doors pass no corrections. Latent API
inconsistency for direct `merge_scan` callers that supply corrections with a
`None`/`""` scope expecting full-scan semantics.

## Verified-correct (traced, no defect)
- Crash path: phase exceptions recorded synchronously per declared detector id
  (`scan.py:158`, `shared_phases_helpers.py:505-556`); reduced ids excluded from
  confirmed inventory and carryover (`merge.py:271-299`); pins at
  `test_reduced_coverage_merge.py`, `test_clean_zero_auto_resolve.py`.
- Exclusion stamp precedes deletion probe for mechanical records, preserving the
  `scan_excluded → excluded` promotion chain (:462-481, :339-373); deletion
  probe precedes suspect wall and narrowed-scope disposition, skips import-only
  records under import merges (:505-522).
- Narrowed-scope branch never sets `scan_verified` and preserves prior
  corroboration kind (:188-192); `_repair_legacy_out_of_scope_stamp` correctly
  distrusts pre-fix stamps (:294-310); scoring independently refuses the
  `scan_verified`+`scan_out_of_scope` pair (`policy/core.py:216-232`).
- Suspect seed for review detectors + confirmed gate correctly hold review work
  during import merges; `force_resolve` fallback threshold path
  (`find_suspect_detectors:122-128`, ≥3 heuristic) is backstopped by the
  confirmed gate whenever `potentials=None`.

## Top 5 (priority order)
1. **M2** — dead `reattribute_auto_resolved`; attested FIXED downgrades verified auto_resolved (HIGH).
2. **M1** — clean-zero carryover confirms deregistered/label-fallback detectors once from stale potentials (MEDIUM-HIGH residual; crash path itself is covered and pinned).
3. **M4** — force-resolve second guard stamps `scan_excluded` on import-only OPEN records the early guard exempts; stamps retain `suppressed` forever (MEDIUM).
4. **M3** — `--force-resolve` help text promises more than the confirmed-gate semantics deliver (MEDIUM-HIGH contract gap; reduced-coverage arm is pinned-correct). `zone_policy`-for-unconfirmed recorded as taxonomy asymmetry to confirm, not a violation.
5. **M5** — `file == "."` scope divergence merge-vs-scoring (wall-gated precondition) + lang-less records processed by every language (MEDIUM).
