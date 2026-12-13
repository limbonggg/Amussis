# Evidence-quality baseline (frozen before-measurement)

Frozen dari measurement worker 2026-12-12, fixture pytest-src (~40k LOC) + django probe.
Ini angka BEFORE — program perbaikan evidence quality diukur terhadap tabel ini.

## Key frozen numbers (pytest primary)

- abstractions collector family → 5-6 dimensi IDENTIK: 54 file sama, 100% shared, 0 unik per dimensi
- 67% codebase (54/81 files) diserahkan ke masing-masing 6 reviewer
- 171/190 pasangan dimensi share ≥1 file; 19 share none (semua melibatkan authorization_consistency KOSONG — collector gap)
- cross-family Jaccard: median 0.224, mean 0.206, max 0.455 (conventions × testing_api)
- conventions × abstractions intersection: 18 files, Jaccard 0.286
- 42.9% dimensi (30/70 pada django-shape) degree ≥9; median degree 8
- django ceiling: 1,196 listed / 1,682 pre-cap (truncation 486); mean degree 4.33 listed / 6.09 pre-cap
- authorization_consistency: evidence list EMPTY pada fixture — collector gap (bug candidate)

## After-measurement targets (diisi setelah implementasi)

| Metrik | Before | After | Delta |
|---|---|---|---|
| dims berbagi evidence identik (abstractions family) | 5-6 | ? | ? |
| max cross-family Jaccard | 0.455 | ? | ? |
| mean evidence files per dimensi (pytest) | ~54/abstractions | ? | ? |
| authorization_consistency evidence count | 0 | ? | ? |
| cross-dim duplicate warn count | unmeasured | measured+visible | — |

Source: evidence-quality-measurement.md (reproduction commands inside).
