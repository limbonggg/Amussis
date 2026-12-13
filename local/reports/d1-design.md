# D1 design — measure-only scan lane (evidence-based, post-spike)

## Use case yang sah (satu-satunya)

Operator di fase execution dengan puluhan item mechanical: sudah memperbaiki sebagian, ingin bukti scan-verified sebelum lanjut — tanpa menguras queue dan tanpa force-rescan (yang me-reset plan_start sebagai hukuman). Lifecycle normal sudah menyediakan workflow::run-scan pada momen yang tepat; lane ini untuk kebutuhan verifikasi di luar ritme itu.

## Invarian (dari spike, terukur)

1. Subjective SCORES dan item identity byte-stable; staleness MARKERS bermutasi by design dan lane ini mempertahankannya (terukur spike ronde-2: mechanical churn men-stamp `needs_review_refresh`/`stale_since`/`refresh_reason` pada dimensi terpetakan via `_mark_stale_on_mechanical_change` — score tidak tersentuh). Ini fitur, bukan insiden: lane measure-only justru MEMbutuhkan stale-visibility. Pin regression test mencakup keduanya: scores stable + markers bergerak sesuai mapping.
2. plan_start_scores TIDAK dikonsumsi — lane ini measurement, bukan lifecycle event.
3. Tidak ada phase transition: `postflight_scan_completed` tidak diemit; display phase sesudah scan == sebelum.
4. Reconcile STRUCTURAL berjalan untuk item mechanical (rekey/resolve) — completion authority tidak dilanggar. Split exact: `apply_plan_reconciliation` (post_scan.py — rekey/resurface/queue structural) TETAP berjalan; `_clear_plan_start_scores_if_queue_empty` dan `_mark_postflight_scan_completed_if_ready` (plan_reconcile_scores.py) DI-SKIP di lane ini — keduanya adalah lifecycle ticks yang mengkonsumsi baseline/menutup fase, bukan measurement. Invarian #2/#3 terpenuhi justru oleh split ini, bukan oleh mematikan reconcile.
5. Queue gate: lane exempt, tapi tidak pernah silently menjadi full scan — flag eksplisit wajib.
6. Provisional expiry TIDAK berjalan di lane ini (expiry adalah lifecycle tick, bukan measurement) — keputusan ini kebalikan dari draft awal spike; alasan: expiry mengubah subjective scores, dan lane ini berjanji tidak menyentuh subjective sama sekali.

## Surface

`amussis scan --measure-only` (bukan --mechanical-only: lane ini measurement semantics, dan subjective memang tidak pernah di-scan apa pun profilnya).

- merge_scan dengan scope mechanical: detector list persis scan normal (subjective memang bukan scan detector); perbedaan ada di sisi plan/lifecycle, bukan sisi merge.
- status/next menampilkan umur measurement terakhir vs scan penuh terakhir bila berbeda (staleness visibility).
- exit code dan output schema identik dengan scan biasa (machine consumers tidak pecah).

## Titik implementasi (dari recon)

- `app/commands/scan/preflight.py::scan_queue_preflight` — exempt lane.
- `app/commands/scan/workflow_reporting.py::_merge` — kondisional: skip `_reconcile_plan_post_scan`'s lifecycle-advancing parts; pisahkan reconciliation structural (rekey/resolve mechanical) dari transisi fase.
- `engine/_plan/sync/post_scan.py` + `pipeline.py` — pemisahan concern di atas adalah pekerjaan terdalam; post_scan reconciliation saat ini satu paket dengan lifecycle advancement.
- progression.jsonl: event `measure_only_scan_completed` berbeda dari scan biasa.

## Risiko yang diakui

- Pemisahan structural-vs-lifecycle di post_scan adalah refactor berisiko menengah; pin invariant byte-stability (subjective assessments, plan_start, phase) sebagai test pertama sebelum refactor.
- Measure-only yang berulang bisa menunda full-scan lifecycle — mitigasi: status menampilkan umur, dan workflow::run-scan tetap diinjeksi phase machine sesuai ritme aslinya.
