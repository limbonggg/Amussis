# Evidence-quality measurement packet (read-only analysis, spawn anytime)

Worktree off main, branch measurement/evidence-quality. Report to local/reports/evidence-quality-measurement.md. NO production changes — measurement only. ABSOLUTE paths.

## R1 — evidence sharing matrix (rv-P1-2 measurement)
1. Create a fixture corpus: use a real multi-module python tree (suggestion: clone a mid-size OSS python project into tmp — NOT the amussis checkout, NOT the downstream consumer workspace). Scan it with the fixture-scan discipline.
2. Run `review --prepare` for all 20 dimensions in the fixture.
3. Measure from the packet artifacts: per-dimension evidence file lists — pairwise overlap matrix, per-dimension unique-vs-shared counts, which collector family served which dimension, how many dimensions share each collector family, how many files are hotspot-only vs representative.
4. Output the numbers table: dimension × (shared-files%, unique-files%, collector-family). This is the quantitative basis for the quota/reorder decision and the owner weight review.

## R2 — coverage ceiling measurement (rv-P1-3 measurement)
On the same artifacts: how truncated is the expected-evidence list per dimension (cap 100)? What fraction of reviewer-visible overlap could even theoretically reach 100%? Report the ceiling distribution.

## R3 — cross-dimension duplicate incidence (rv-P1-4 measurement)
If review artifacts with findings exist for the fixture, count same-file-same-summary findings across distinct dimensions — the multi-counting incidence rate. If no review artifacts exist, measure the structural precondition instead: how many dimensions' prompts invite the same hotspot files (overlap with R1).

## Rules
No fixes — numbers only, with the exact reproduction commands. The measurements feed the owner decision on evidence quotas and weight review; do not pre-decide policy in the report, but do state what each number implies.
