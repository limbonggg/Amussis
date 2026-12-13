# Measurement re-run protocol — after D2 lands

Baseline frozen: evidence-baseline-frozen.md (pytest-src fixture protocol, evidence-quality-measurement.md §R1).

## Procedure (same fixture, same commands)

1. Clone pytest (same commit depth-1) → /tmp/fixture-after; scan with same flags.
2. review --prepare all 20 dims; extract evidence_files per batch from packet artifacts.
3. Compute the SAME metrics as baseline.

## Comparison table to fill

| Metrik | Before (frozen) | After | Verdict |
|---|---|---|---|
| dims sharing identical evidence list (abstractions family) | 5-6 | ? | target 0-1 |
| mean per-dim unique-file share (abstractions family) | 0% | ? | target >30% |
| max cross-family Jaccard | 0.455 | ? | target <0.30 |
| evidence files per dim (mean, family) | 54 | ? | expected quota-sized |
| authorization_consistency evidence count (fixture w/ auth patterns) | 0 | ? | target >0 when patterns exist |
| cross-dim duplicate warnings at import | invisible | visible count | informational |

## D3 decision inputs from the rerun

- Residual overlap after discrimination: if family dims still share >50% evidence, ranking signals are weak — D3 group-cap urgency rises.
- If overlap collapses and unique-share high, multi-counting structurally reduced — D3 may be unnecessary; document either way.
- The dedup-warning count quantifies true duplication incidence — if near zero, the dedup concern was theoretical; if high, the trio-cap question is live.
