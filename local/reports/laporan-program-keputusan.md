# Laporan Program Keputusan Owner — evidence quality + measure-only scan

> Program lanjutan setelah penutupan program utama. Owner mendelegasikan keputusan penuh; dokumen ini adalah pertanggungjawaban dengan evidence.

## 1. Mandat dan koreksi awal

Owner: "ambil keputusan terbaik dan maksimal" atas tiga pertanyaan (scan gating, evidence quality, bobot elegance). Tiga koreksi factual disampaikan dan diperbaiki sejak awal: (1) D1 bukan slice kecil — scan adalah lifecycle event; (2) dedup tidak boleh auto-merge — completion authority; (3) komposisi bobot yang benar 22+22+12+10=66/123, bukan kutipan awal; cap 25-30% ditarik sebagai tidak terderivasi.

## 2. Spike evidence (sebelum implementasi apapun)

D1 invariant spike (local/reports/d1-invariant-spike.md, dua ronde):
- subjective scores/items byte-stable across scans — suspect guard bekerja
- staleness markers bermutasi by design (needs_review_refresh) — fitur, bukan bug; lane mempertahankannya
- plan_start consumed pada resolution scan — scan adalah lifecycle phase-transition event, mengubah desain D1 secara fundamental: yang dibutuhkan measurement-without-transition semantics

## 3. Yang diimplementasikan

### 3a. Display/math coherence (merged, PR #48)
Collapse Elegance kini weighted persis pool math (persisted configured_weight → key lookup → equal fallback), placeholder excluded seperti pool. Pin: 76.4/66.4 assessed-weighted, 70.0 placeholder-excluded, fallback unweighted untuk keyless rows.

### 3b. Evidence discrimination (merged, PR #49)
- Per-dimension ranking: 20 scorer rubric-justified, rerank di choke point, deterministic total order
- Quota pool-scaled min(25, ceil(pool/2)) floor 3 — justification disimulasikan pada baseline (fixed quota gagal diskriminasi di pool kecil)
- Warn-only duplicate visibility: metadata informational + Warning render, fingerprint-excluded (invariant ter-pin byte-identical) — zero disposition effect
- Authorization fallback pola-auth; empty tetap honest bila benar-benar tidak ada sinyal
- Hasil terukur: identical groups 6→0, cross-family median J 0.224→0.107, slots 589→286

### 3c. Measure-only scan lane (merged PR #50 + hardening follow-up #51, keduanya merged)
Post-merge review menemukan 6 findings — semua terverifikasi real di HEAD, semua diperbaiki di #51 dengan pins (dua behavioral defect: library-path contradiction force-rescan, history-refresh no-op pada measurement rows; empat coherence: satu-dialek gate count, freshness placement, wording jujur, docstring). Ini menaikkan keyakinan lane di atas level merge awal.
`scan --measure-only` — refresh mechanical truth mid-queue tanpa lifecycle semantics:
- structural reconciliation berjalan (rekey/resurface mechanical); lifecycle ticks tidak (plan-start frozen, phase tidak maju, expiry ditunda)
- staleness marking tetap berjalan — honesty signal
- scan gate tetap blocked via lifecycle_scan_count folding — measurement tidak pernah membuka lifecycle
- 7 invariant pins live-verified; narrowing jujur terdokumentasi: pruning subjective menunggu full scan berikutnya

## 4. Measurement re-run (selesai — measurement-final.md)

Tabel numerik lengkap di measurement-final.md. Temuan lensa-baru: within-family overlap residual (23/25 shared pada pair tertentu) adalah konsentrasi corpus, bukan kegagalan scorer — ordering tetap divergen (rank shift mean 5.5). Kesimpulan: diskriminasi struktural tercapai; residual = evidence-truth.

## 5. Keputusan D3 — CASE A: bobot TIDAK diubah

Evidence: cross-family overlap runtuh, within-family residual explained, dedup incidence tidak terbukti masif. Dengan diskriminasi evidence, penilaian independen per dimensi meaningful — rebalance menyelesaikan masalah yang sudah tidak ada dengan biaya migrasi + discontinuity. Reversible: bila measurement masa depan di corpus berbeda menunjukkan duplikasi findings tinggi, CASE B terbuka kembali. Framework lengkap: d3-decision-framework.md.

## 5b. Status akhir program keputusan

- PR #48 display/math coherence — MERGED @4e701e1
- PR #49 evidence discrimination — MERGED @ed5f65c
- PR #50 measure-only lane — MERGED @c8f9d55
- PR #51 measurement-lane hardening — MERGED @096dc3d (semua 9 lane hijau, termasuk tests-windows; Kilo findings = 0 setelah triage)
- Measurement final + django-scale verification terdokumentasi di measurement-final.md
- D3 CASE A decision: bobot tidak diubah, reversible dengan data baru
- Dokumen ini adalah penutupan formal; program otonom berikutnya berjalan terpisah di laporan program otonom.

## 6. Yang dipelajari dari prosesnya

1. **Spike-first membayar** — desain D1 berubah fundamental oleh 20 menit pengukuran fixture (scan = lifecycle event, staleness marking by design). Tanpa spike, lane akan dirancang salah.
2. **Koreksi advisor berbasis file:line bernilai tinggi** — tiga overclaim mekanisme terkoreksi sebelum menjadi implementasi salah (quota-tanpa-ranking, dedup-auto-merge, komposisi bobot). Dua invariant violation tertangkap mid-flight (fingerprint hash, scan_count leak) — keduanya menjadi pin permanen.
3. **Measurement disiplin before/after** — frozen baseline + same-commit fixture membuat klaim perbaikan terukur, dan lensa-baru (within-family) muncul justru karena pengukuran jujur, bukan hanya angka target.
4. **Narrowing jujur mengalahkan overclaim** — lane tidak memisahkan boundary pipeline penuh (too invasive); klaim dipersempit terdokumentasi di semua surface. Pengguna tahu persis apa yang lane lakukan dan tidak lakukan.

## 7. Risiko tersisa dan hutang disadari

- Within-family overlap corpus-driven: pada corpus dengan hotspot terkonsentrasi, reviewer lintas dimensi tetap melihat file sama dengan emphasis berbeda. Dinilai legitimate; warn-only visibility menangkap duplikasi findings-level.
- Quota 25/half-pool adalah knob policy berjustifikasi simulasi — pada corpus raksasa (django), 25 file per dimensi mungkin terlalu tipis untuk beberapa rubrik; dapat ditune dengan measurement lanjutan tanpa perubahan desain.
- Lane measure-only menunda pruning subjective ke full scan — di-documented behavior; pengguna yang hanya measure-only selamanya tetap dituntun oleh phase machine ke full scan pada ritme lifecycle.
