# CQ final sweep packet (spawn after package split merges)

Worktree off new main, branch fix/codequality-final-sweep. ABSOLUTE paths. Report to local/reports/cq-final.md.

## CQ3 execution (census-driven, SMALL)
From the completed census (evidence-quality-measurement.md §CQ3, script local/reports/cq3-census.py):
- Delete ONLY the 20 high-confidence internally-unused rows (208 LOC total) — verify each against the census table, never go beyond it.
- The facade-alias hygiene question (116/133 surface rows are unused facade re-export aliases): decide per-face — aliases that exist "because the facade re-exports everything the owner defines" are deliberate door surface, NOT dead code; trim only where the census shows the alias serves no door purpose. Document the rule applied. When uncertain: keep, mark in report.
- Re-run the census script post-deletion; the counts must match the prediction.

## CQ4 WorkItem NotRequired typing
WorkItem TypedDict (now in contracts/state_types post-ports) — audit which keys are truly optional vs required-by-construction; tighten total=False where honest. Verify against the state schema validation (validate_work_item) — type and runtime validation must agree. Small, careful.

## CQ2 naming conventions
The detect_*_result convention audit: find functions violating the documented naming contract (bare detect_* returns findings only; _result suffix carries status). Mechanical renames where a function is misnamed — LSP references first for every rename, all callers in the same commit. Skip anything ambiguous; report it instead.

## CQ5 import hygiene
from __future__ import annotations consistency sweep — the convention is essentially universal; add where missing in production files, and clean any dead imports the sweep reveals. Mechanical.

## Acceptance
Each item its own commit within the branch; counts before/after; zero behavioral change (broad sweep green); nothing beyond census evidence for deletions.
