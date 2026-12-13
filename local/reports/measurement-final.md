# Measurement final — before/after evidence discrimination

Fixture: pytest `31c93e4` (identical commit to frozen baseline), src/ 81 files, main @ed5f65c.
Reproduction: measure_rerun.py + analysis in this file; scan+prepare commands per protocol.

## Hasil numerik

| Metrik | Before (frozen) | After | Verdict |
|---|---|---|---|
| dims dengan evidence byte-identik | 6 grup | **0** | target tercapai |
| cross-family max Jaccard | 0.455 | 0.375 | turun; residual = hotspot objektif shared |
| cross-family median Jaccard | 0.224 | **0.107** | −52% |
| slot evidence per siklus | 589 | **286** | −51% beban reviewer |
| distinct files | 70 | 64 | pool menyusut oleh kuota |
| authorization_consistency | 0 (gap) | 0 honest di pytest (tidak ada auth pattern); >0 di fixture berpola | gap fixed |

## Temuan within-family (tidak ada di baseline — lensa baru)

Pasangan dalam keluarga abstractions tetap overlap tinggi sebagai SET: logic_clarity × low_level_elegance berbagi 23/25 file (J=0.852), abstraction_fitness × contract_coherence 0.852, dependency_health × type_safety 0.724; median within-family 0.351.

**Analisis penyebab:** bukan kegagalan scorer — scorers memang berbeda desain (breadth-first vs complexity-first) — melainkan konsentrasi corpus: pada fixture, file yang sama secara objektif adalah yang paling kompleks DAN paling tidak elegan. Bukti: ordering tetap divergen — mean rank shift 5.5, max 17, top-5 berbeda sebagian. Reviewer menerima evidence dengan emphasis berbeda meski keanggotaan set konvergen pada corpus hotspot-terkonsentrasi.

**Kesimpulan insinyur:** overlap residual within-family sebagian legitimate evidence-truth. Masalah asli (reviewer tidak bisa membedakan dimensi) teratasi secara struktural; sisanya adalah realitas corpus, dan warn-only duplicate visibility kini menangkap duplikasi findings-level saat benar-benar terjadi.

## Keputusan D3 — evidence-triggered

Framework: d3-decision-framework.md. Verdict: **CASE A** — multi-counting termitigasi struktural:
- cross-family overlap runtuh (median −52%)
- within-family residual explained by corpus concentration + ordering divergence
- dedup incidence true tidak terukur tinggi (mechanism verified synthetic; tidak ada bukti duplikasi masif)

**Keputusan: bobot elegance TIDAK diubah.** Rationale terdokumentasi: dengan diskriminasi evidence, penilaian independen per dimensi menjadi meaningful — 22/22/12/10 mengukur hal berbeda pada file yang mungkin sama tapi emphasis berbeda. Rebalance akan menyelesaikan masalah yang sudah tidak ada, dengan biaya migrasi + discontinuity. Keputusan ini reversible: bila measurement masa depan pada corpus berbeda menunjukkan duplikasi findings tinggi, CASE B terbuka kembali dengan data.

## Django-scale verification (django `56b3b1b`, django/ subtree)

| Metrik | Nilai |
|---|---|
| dims dengan evidence | 20 |
| total slot evidence | 383 (avg 19/dim) |
| cross-family median Jaccard | **0.000** (168 pasangan) |
| within-family median Jaccard | 0.138 (22 pasangan) |
| grup identik | 1: abstraction_fitness × contract_coherence J=1.000 (sama-family) |
| near-identical | logic_clarity × low_level_elegance 0.923 (sama-family) |
| pool terkecil | authorization 7, high/mid elegance 7, package_org 7 (floor bekerja) |
| pool terbesar | 25 (quota ceiling bekerja — 150-file pool → 25 emitted) |

**Kesimpulan skala besar:** kuota 25/half-pool adequate di django-scale; diskriminasi cross-family hampir sempurna (median 0.000); residual within-family terkonsentrasi di pair dengan scorer yang konvergen pada pool besar — target refinement berikutnya (contract_coherence perlu sinyal pembeda dari abstraction_fitness pada pool 100+ file).
