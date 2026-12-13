# D1 invariant spike — evidence report

Fixture: /tmp/spike-d1 (python, 2-3 functions). Method: byte-hash comparison of state/plan subtrees across mid-cycle scans via gate-exempt profile.

## Verdict matrix

| Subtree | Scan menambah findings | Scan me-resolve findings |
|---|---|---|
| subjective_assessments | STABLE | STABLE |
| subjective work items (20) | STABLE | STABLE |
| queue_order / clusters | STABLE | STABLE |
| mechanical dimension_scores | changed (intended) | changed (intended) |
| mechanical work items | +2 new (intended) | resolved (intended) |
| **plan_start_scores** | STABLE | **RESET to {} — phase transition** |

## Key findings

1. **Subjective state: scores dan item byte-stable, TAPI staleness-marking bermutasi by design** — scan mechanical men-stamp `needs_review_refresh`/`stale_since`/`refresh_reason=mechanical_issues_changed` pada dimensi yang terpetakan (16/49 detector marks_dims_stale) ketika mechanical issues berubah. Score itu sendiri tidak tersentuh. Ini BUKAN bug — ini persis properti "ditandai stale" yang dijanjikan escape hatch, dan sudah ada. Keputusan desain: lane measure-only MEMPERTAHANKAN marking ini (menyembunyikannya tidak jujur); yang disuppress hanya lifecycle ticks. (Koreksi atas spike ronde 1 yang mengukur kasus assessments kosong — temuan ini dari ronde 2 dengan delivered assessment design_coherence=80 + churn orphaned.)
2. **Scan adalah lifecycle phase-transition event, bukan pengukuran murni** — `postflight_scan_completed` memajukan fase dan mengkonsumsi plan_start_scores. Inilah coupling sesungguhnya: gate melindungi lifecycle integrity, bukan integritas data subjective.
3. Konsekuensi desain D1: `--mechanical-only` yang benar = scan yang me-refresh mechanical truth TANPA memicu transisi fase lifecycle. Ini semantics baru (measurement-without-transition), bukan flag pembuka gate. Ukuran slice: menengah, menyentuh sync/pipeline + post_scan + preflight.
4. Provisional expiry berjalan di scan apa pun — perlu diputuskan apakah ikut lane mechanical (kemungkinan ya: itu mekanisme mechanical-truth).

## Desain kandidat (untuk implementasi)

- `scan --measure-only` (nama lebih jujur dari --mechanical-only): menjalankan detector mechanical + merge mechanical-scoped, menyimpan mechanical truth, tetapi:
  - tidak memicu postflight_scan_completed / transisi fase
  - tidak mengkonsumsi plan_start
  - staleness marking berjalan normal (sudah built-in: needs_review_refresh) — lane tidak menyembunyikannya
  - reconcile plan tetap berjalan untuk item mechanical yang resolve (completion authority: scan merge memang boleh resolve mechanical — beda dengan subjective)
- Gate preflight: lane ini exempt, tapi force-rescan tetap ada untuk full-scan semantics.
