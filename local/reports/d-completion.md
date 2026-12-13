# Packet D completion — type-safety annotations (post-merge addendum)

Worktree `/home/viclatez/w-d` was removed after merge; commit `87d4249`
landed via merge `39521da` ("Merge type annotations and fail-closed
disposition validation") on local main. This file corrects the Gates record:
the broad sweep below ran on the **pre-amendment** commit; the fail-closed
amendment was verified by targeted suites + gates, not a full re-sweep.

## Gates (corrected chronology)

- Pre-amendment commit: `make lint`, `make typecheck` (629 files), `make arch`
  pass; `pytest -q tools/arch/` 60 passed; affected suites 260 + 516 + 2508 +
  928 passed.
- Broad sweep `pytest -q` on the pre-amendment commit — 13693 passed,
  20 skipped, **1 failed**:
  `test_scorecard.py::TestScorecardRendering::test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`.
  Verified pre-existing (fails identically on pristine HEAD) — the PIL/font
  environmental failure the packet exempts. **This sweep does not describe
  HEAD `87d4249`.**
- Post-amendment (fail-closed correction): `make lint`, `make typecheck`
  (629 files), `make arch` pass; tools/arch + disposition-map + plan suites
  1158 passed; fail-closed pins pass
  (`test_unknown_decision_refuses_fail_closed`,
  `test_unknown_disposition_decision_refuses_organize_exit3`).
- Post-merge verification on main (`39521da`): the two pin suites above
  re-run green (53 passed); merged `organize_policy.py` confirmed to carry
  `UnknownDispositionDecision` raises in both validators.
- No full broad sweep was re-run on `87d4249`; the w-d worktree no longer
  exists to re-run it in. Residual risk: the amendment's blast radius is the
  organize-validation path (plan_triage facade export, organize_rendering
  gate catch, two validators), covered by the 1158-test plan/disposition run
  plus the pins; a full sweep on merged main remains advisable pre-push.
