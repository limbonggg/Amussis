# Laporan Final — Program Perbaikan Amussis

> FINAL — main @e3e9a58. 11 PR merged dan diverifikasi; tidak ada open PR; remote hanya branch `main`; open security alerts: 0.

## 0. Ringkasan eksekutif

**Mandat (1)-(7) terpenuhi.** Angka-angka kunci:

- **Validasi end-to-end terbukti**: siklus live pada workspace konsumen 68k LOC — scan→review→triage→execute→rescan; blind re-review naik 74.5→81.5 setelah perbaikan dieksekusi agen melalui queue Amussis sendiri. Root cause D-reset ditemukan (alias `scores` hilang di importer — payload terdegradasi senyap) dan di-pin end-to-end.
- **11 PR merged ke main** (#36-#38, #40-#47): konsolidasi hardening lengkap, CI/CD maximal, batch fasad struktural, Windows spawn helper, ratchet ukuran modul, narrow schema ports, reconciliations. **#46 package split terakhir dan #47 sweep akhir codequality merged** — program eksekusi selesai; tidak ada item tersisa. ~150 temuan dari 13 lensa dipetakan, dieksekusi, dan direkonsiliasi per-baris — tidak ada yang di-drop.
- **Ratchet tidak pernah dilanggar arahnya**: upward edges pinned 27→**5**, facade bypass pairs total 369→**41** (state 272→14, scoring 46→25, plan 64→**2**, work_queue/concerns/framework nol — diverifikasi langsung pada main final), cross-layer static cycles **0**, modules-in-cycles 5→3. Census ukuran modul 55→53. Root `_plan` yang tadinya 18-file god-surface kini `__init__.py` saja. Setiap angka machine-verified, bukan klaim.
- **Windows benar-benar bekerja**: 3 defect cross-platform nyata diperbaiki berantai (spawn session, double-escaping shim, precedence resolver) — lane Windows hijau dengan 13,447 test pass, jscpd berfungsi pertama kalinya.
- **Harness-control integrations dihapus total** — grep-verified; SKILL.md satu-satunya paradigma. Subjective mirrors retired dengan teaching error; QUARANTINED loophole ditutup; preflight option-A didokumentasikan.
- **CI/CD + security posture lengkap**: 8 lane required + py313 + dependabot (version updates + vulnerability alerts + automated security fixes) + secret scanning dengan push protection + CodeQL custom — termasuk alert #9 (clear-text-logging di log_fallbacks.py) yang muncul pasca-refactor: terbukti false positive karena modul itu justru implementasi pencegahannya (type-name-only logging, action literal statis di semua call site) — dismissed dengan justifikasi evidence di record publik; **open alerts: 0** + dependabot aktif + freeze closure lengkap.

Sweep akhir codequality menutup eksekusi: census re-derived membuktikan hanya 19 export benar-benar mati (172 LOC — bukan 208; census awal overestimasi karena base berubah), sisanya facade aliases yang disengaja; ditambah typing/naming/import hygiene — total -212 baris netto. Keputusan yang menunggu owner: §12 (subjective-scan gating + evidence-quality direction) — keduanya tradeoff produk yang sengaja tidak diputuskan sepihak.

## 1. Mandat dan cakupan

Mandat owner: (1) validasi end-to-end Amussis via siklus live bractea — **SELESAI**; (2) seluruh temuan telaah 13-lensa dieksekusi tanpa kecuali; (3) perbaikan oleh worker perbaikan dengan arsitek sebagai integrator; (4) integrasi harness-control (hermes/codex-style) dihapus — SKILL.md satu-satunya paradigma; (5) tidak ada nama internal development di artefak public; (6) CI/CD diperhatikan maksimal dan berjangka panjang; (7) AGENTS.md tetap akurat untuk seluruh agent.

## 2. Validasi lapangan bractea (selesai, terverifikasi langsung)

- Branch `amussis/code-health-v2` @4144745: 15 commit amussis-driven, **910 cargo tests hijau** (diverifikasi langsung, bukan klaim implementor).
- 2 siklus penuh scan→review→triage→execute; blind re-review mean 74.5→81.5 across 20 dimensi.
- Temuan lapangan kritis: **D-reset** (root cause terbukti saat perbaikan: payload cycle-2 memakai ejaan `{"scores": ...}` dan importer tidak punya alias — scores diam-diam dibuang, import terdegradasi ke issues-only sambil melaporkan sukses; force-rescan TIDAK bersalah. Diperbaiki dengan alias + refusal keras untuk key score-bearing tak dikenal), **D-loop** (backlog disposition respawn mini-triage 7-stage, id resolved ter-reopen), **D-detector** (forced `-W clippy::cargo` membatalkan suppressions yang justified — tervalidasi sebagai critical).
- Metrik friksi: 108 blocked resolves/cycle, rasio bookkeeping:produktif 3.87.

## 3. Eksekusi perbaikan — status per slice

| Slice | Status | Bukti |
|---|---|---|
| batch pertama (score-verified invariant, trust boundary, docs contract, cluster completion) | **MERGED ke main** (PR #36, 10:19Z) | Kilo pass, CI hijau |
| Scoring channel correctness (S1-S9 + D-C) | Terintegrasi di PR #37 | 11.464 sweep slice |
| State merge precedence (M1-M10) | Terintegrasi | 11.458 sweep |
| Queue completion authority (Q1-Q18 + D-loop) | Terintegrasi | 11.483 sweep |
| Review import integrity (P0/P1/P2 + D-reset) | Terintegrasi | 1.400 suite review |
| Rust diagnostic identity (§1-§8, §12-13, D-B/D-detector) | Terintegrasi | 11.353 sweep |
| Rust coverage honesty (§9-§11) | Terintegrasi | 277 pin rust |
| Scan performance | Terintegrasi | dupes bucketing + prefetch isolation |
| CLI contract (C1-C12) | Terintegrasi | 11.484 sweep |
| Agent UX (F2-F13, SKILL v35) | Terintegrasi | F2 dikoreksi live |
| Security hardening (S2-S4) | Terintegrasi | 12.418 sweep |
| Test hermeticity (H/M/S/R/C) | Terintegrasi | guard menangkap 2 spawn live |
| Harness removal (keputusan owner) | Terintegrasi | SKILL.md paradigma tunggal |
| D-L focus guard relaxation | Terintegrasi | fail-pre/pass-post terdemonstrasi |
| Artifact naming hygiene | Terintegrasi | 91 test rename, surface bersih |
| CI/CD audit + fixes | **MERGED** (PR #38) | 8 lane hijau, freeze closure, dependabot |
| residuals engine/narrative | **MERGED** di konsolidasi #37 | sweep hijau |
| Narrative temporality (N1/N2) | **MERGED** di #37 | temporal-wedge suite |
| fase struktural (A1-A10, CQ1-5) | **MERGED** (PR #40/#41/#43/#46 + sweep) | bypass 369→41, root _plan = init saja |
| Evidence quality measurement | **SELESAI** — angka nyata §12b | evidence-quality-measurement.md |

## 4. Keputusan architect (ringkasan)

- D-A: elegance trio tidak digabung — owner mandate 20 dimensi dipertahankan; dedup cross-dimension sebagai gantinya.
- D-B/D-detector: clippy pedantic/cargo/restriction de-forced; detector backlog zero-weight; tervalidasi lapangan.
- D-C: pool fraction proporsional terhadap assessed weight.
- D-J: cargo build.rs execution didokumentasikan + preflight warning, bukan refuse-by-default.
- D-L: focus merelaksasi guard intra-cluster — friksi 108-blokir/cycle kini punya escape in-product.
- D-M: future_proofing = gate publishable+versioned, bukan zero-weight.
- QUARANTINED scoring: quarantine kini bebankan ke skor di semua mode — sebelumnya score-free, celah kejujuran (omisi reviewer bisa melaundry debt terbuka keluar dari strict score).
- D-Q: F5 keep-both suites — board Windows-bound, demosi menghemat nol wall-clock.
- Harness removal: full clean cutover tanpa shim.
- Branch protection: enforced di main (8 contexts, tanpa approval requirement — deviasi terdokumentasi untuk workflow solo+agent).

## 5. Bukti kualitas proses

- Setiap slice: pin fail-pre/pass-post, review ganda, sweep 11.3-12.4k tests hijau.
- Integrasi menangkap kegagalan cross-slice nyata (3 pin vacuous, facade bypass ×4, directives-vs-cli collision) — bukti verifikasi integrasi bekerja, bukan formalitas.
- Meta-gate hermeticity menangkap test vacuous lintas-slice segera setelah diaktifkan.

## 6. Risiko dan residu (jujur)

- Perf: graph-only ~65% win, aggregate masking cache masih iterasi berikutnya (D-N, EngineResidualWorker).
- M1 scan-side plumbing: follow-up terjadwal (D-P).
- §9.3 TS short-body: deferred fase struktural (framework-wide decision).
- PIL/font scorecard test: environmental Fedora-vs-Ubuntu, pre-existing di main, bukan defect program.
- CodeQL default-setup aktif via API; custom workflow di branch CICD — disable default setelah custom terbukti hijau.

## 7. CI/CD jangka panjang

- F1 CRITICAL closed: branch protection enforced (sebelumnya seluruh gate topology advisory).
- F3 supply chain: SHA-pin seluruh actions + freeze ci.txt + dependabot (branch siap).
- F6: tests-py313 early-warning lane non-required.
- F5: keep-both dengan bukti biaya.
- F2: CodeQL diaktifkan.

## 8. Perkembangan lanjutan (12 Des sore, UTC)

Terverifikasi/terintegrasi ke konsolidasi sejak draft pertama:
- **Root cause reset-dimensi terkoreksi** (lihat §2): alias payload, bukan force-rescan. End-to-end pin mereproduksi bentuk payload bractea persis.
- **QUARANTINED scoring**: celah kejujuran ditutup (architect decision).
- **CodeQL harvest pertama**: 8 alert high — 3 blocking dibuktikan REAL dan diperbaiki di root (exception text + document-controlled keys mencapai log channels; traceback exc_info bocor); 5 false positive dengan dismissal teknis terdokumentasi. Bonus: `RepairReport.summary` tidak lagi echo keys dokumen.
- **Windows lane conformance**: 4 test diperbaiki portabel + **bug produksi nyata ditemukan**: `start_new_session=True` raise ValueError di Windows CPython — jscpd tidak pernah bekerja di Windows sama sekali. Spawn guard juga dilengkapi (Windows audit executable=None).
- **State shim umbrella**: 81→25 exports di bawah exact-set ratchet baru; L4 root edges turun 7→6.
- **Narrative temporality**: surface status/next/plan kini membedakan never-resolved vs reopened, scope-coherent, JSON-visible.
- **engine/state_api.py**: facade engine-local menyelesaikan tension facade-rule vs root-edge-budget — langkah pertama narrow-port (A5).
- **CodeQL default setup dinonaktifkan**; custom workflow jadi satu-satunya analyzer.

## 9. Gelombang berikutnya (status 14:00Z)

**Structural hardening batch (fasad/doors/seam/inversi):**
- A3 state shim umbrella: 81→25 exports, exact-set ratchet baru, L4 root edges 7→6. TERINTEGRASI.
- A1 facade laundering: 22 helper completion_decisions jadi public API, registry mutation surface tertutup, framework ratchet baru mengukur kelas bypass yang sebelumnya tak terlihat. SELESAI di branch, integrasi setelah #37.
- Rust cache cycle: broken via support_strip leaf extraction — modules-in-cycles 5→3. TERINTEGRASI.
- A9 duplicate definitions: satu instance terbukti non-issue (sync.dimensions adalah delegate canonical, bukan duplikat divergen); sisanya TERBUKTI TERTUTUP di fase struktural — review_coverage.py dihapus, definisi canonical tunggal di snapshot.py.

**Fase evidence quality:** measurement selesai — angka nyata di §12b (5-6 dimensi menerima evidence identik, 67% codebase ke tiap reviewer pada corpus kecil, Jaccard matrix + ceiling distribution terukur). Implementasi perbaikannya menunggu keputusan owner (§12).

## 10. Integrasi — apa yang dibuktikan proses

Integrasi bukan formalitas — ia menangkap defect nyata yang tidak terlihat oleh sweep per-slice:
1. **3 pin vakum** (assertions yang selalu benar) — meta-gate test-integrity menangkapnya; diperkuat dengan segment-scoping setelah pytest capture-noise terpetakan.
2. **Facade bypass cross-slice** — diselesaikan dengan facade engine-local `state_api` baru, yang sekaligus menutup tension facade-rule vs root-edge-budget TANPA menaikkan budget apapun (arah ratchet dihormati: baseline malah turun 272→259 secara kumulatif).
3. **Runtime cycle** `_source_cache⇄support_text` — diputus dengan ekstraksi leaf `support_strip`; modules-in-cycles 5→3.
4. **Windows lane** mengungkap 2 bug produksi cross-platform nyata + 1 bug quoting ganda (escaping ganda di boundary CreateProcess) — jscpd kini genuinely bekerja di Windows untuk pertama kalinya, bukan sekadar test diperbaiki.
5. **Windows transitive-closure gap** di CI freeze — dependabot/CI audit menangkap bahwa freeze Linux-only membiarkan 2 package Windows mengambang unpinned.
6. **Edit-path leak** — pelajaran proses: relative paths ter-resolve ke main checkout; semua paket worker kini memandatkan absolute paths.

## 11. Batch hardening struktural pertama — hasil terukur

Empat slice struktural selesai dan sudah di-merge trial dalam satu integration tree (arch suite + facade lint + suites kunci hijau pada union):

| Slice | Hasil terukur |
| --- | --- |
| A1 facade redesign | 22 helper private→public API di owner; registry mutation surface tertutup (snapshot accessors); framework facade rule baru — kelas bypass yang invisible kini terukur |
| A4 intelligence doors | **99 bypass pairs dimigrasi** lewat doors; baseline state 272→178, scoring 46→28; zero intelligence bypass rows tersisa; state_api terdokumentasi sebagai door state+scoring |
| A6 hook seam | Dead public write door dihapus; kontrak seam tertulis; upward edges 27→25 |
| A8 framework reach | Reach L2→L4 policy terinversi via bootstrap sync (frozen catalog vs live registry, cold-order verified); edge lain hilang → union budget **27→24** |

Konflik integrasi diselesaikan dengan union arithmetic yang sudah diverifikasi mesin (bukan aritmetika tangan): pins 24 = 17+1+2+2+1+1 persis.

## 12. Pertanyaan arah produk untuk owner

Satu keputusan arah yang sengaja saya tunda karena ini tradeoff bisnis, bukan teknis: **apakah subjective work yang pending boleh memblokir mechanical scanning sama sekali?**

Evidence yang terkumpul selama program:
- Preflight memblokir plain scan ketika queue berisi subjective re-review yang belum dinilai — mechanical truth (dead code, complexity, security) disandera oleh pekerjaan subjective yang belum selesai.
- Untuk workspace besar, re-review 20 dimensi adalah pekerjaan mahal; operator yang hanya butuh mechanical truth tetap terblokir.
- Option yang diimplementasikan (A): hanya stale-canonical + provisional-expiry yang boleh plain rescan. Alternatif yang tidak dipilih: (B) subjective tidak pernah memblokir mechanical scan — skor subjective hanya basi, ditandai; (C) blocking total seperti sebelumnya.

Rekomendasi saya: tetap A sebagai default, tapi tambahkan escape hatch terdokumentasi `scan --mechanical-only` yang men-scan mechanical lanes tanpa menyentuh subjective state (skor subjective ditandai stale, tidak hilang). Ini menjaga score honesty (tidak ada silent completion) tanpa menyandera mechanical truth. **Keputusan ada di owner** — implementasi ~1 slice kecil setelah diputuskan.

### Pertanyaan kedua (evidence quality, kini dengan angka)

Pengukuran membuktikan bias evidence kuantitatif: 5-6 dimensi menerima list file yang IDENTIK (100% shared, 0 unik) dari satu keluarga collector, dan pada corpus kecil 67% codebase diserahkan ke setiap reviewer — tidak ada diskriminasi per-dimensi. Opsi perbaikan:
- (a) **Reorder prioritas per-dimensi + kuota file representatif** — murah, tetap shared collector tapi tiap dimensi melihat subset berbeda lebih dulu. Rekomendasi saya sebagai langkah pertama.
- (b) Collector per-dimensi penuh — mahal, 20 implementasi, tapi diskriminasi total.
- (c) Stratified sample (hotspot + random-clean + high-importer) — menengah; mengurangi bias hotspot sistematis.
Dan untuk incoherence elegance-trio: mandate D-A Anda (pertahankan 20 dimensi) tetap berlaku — yang bisa dieksekusi tanpa keputusan baru: cross-dim dedup saat import/merge + koherensi display-vs-scoring. Rebalance bobot (elegance trio+design = 53.7% pool subjective) butuh keputusan owner setelah melihat angka di §12b.

## 12b. Evidence quality — pengukuran pertama (angka nyata)

Pengukuran pada dua corpus nyata (pytest src ~40k LOC, django — untuk skala):

- **Keluarga collector `abstractions` melayani 5-6 dimensi dengan list file yang IDENTIK** — 54 file yang sama, 100% shared, 0 unik per dimensi. Reviewer buta untuk abstraction_fitness, contract_coherence, dependency_health, logic_clarity, low_level_elegance menerima bukti yang sama persis, lalu skornya ditimbang independen — satu hotspot bisa dicharge hingga 6 rubrik.
- Pada corpus kecil: 67% dari seluruh codebase diserahkan ke masing-masing 6 reviewer — tidak ada diskriminasi per-dimensi sama sekali pada skala itu.
- 171 dari 190 pasangan dimensi berbagi file; pasangan cross-family mencapai Jaccard 0.455.
- Cap 100 file: django menunjukkan 1,196 listed dari 1,682 pre-cap — ceiling coverage teoritis turun signifikan pada skala besar; angka truncation kini terukur.
- Implikasi untuk keputusan owner: kuota per-dimensi atau reorder prioritas adalah perbaikan yang evidence-based, bukan selera; angka overlap memberikan baseline untuk mengukur perbaikannya. Report lengkap dengan reproduksi exact: `local/reports/evidence-quality-measurement.md`.

## 13. Status penutupan final

**Merged ke main (11 PR):** #36 batch pertama; #37 konsolidasi hardening 12-lensa; #38 CI/CD maximal; #40 batch fasad struktural (22 API publik, 99 pasang bypass termigrasi); #41 shared Windows spawn helper; #42 ratchet ukuran modul; #43 narrow schema ports (state bypass 272→14, cross-layer static cycles zero); #44 ceiling reconciliation broken-main; #45 koherensi docs; #46 package split; #47 sweep codequality. **Semua merged.** #47 sweep akhir codequality menutup eksekusi: CQ3 census-driven (19 export mati, 172 LOC), CQ4 typing audit, CQ2 naming `_result`, CQ5 import hygiene — -212 baris netto, board hijau tiga platform.

**Verifikasi main final:** merge-commit CI pada e3e9a58 hijau penuh — seluruh lane required + tests-windows + tests-py313 success, zero pending; 13,500 test pass pada broad sweep py311 lokal (satu-satunya failure: scorecard PIL/font environmental, reproduksi pada main bersih); smoke end-to-end pada tree final (scan/status/next dengan canonical subjective IDs); facade lint bersih; seluruh ratchet hijau pada main itu sendiri.

**20 branch merged dihapus; 19 worktree stale dibersihkan.**

## 14. Evaluasi jujur arsitek

Yang berjalan baik: disiplin ratchet membayar berulang kali — setiap integrasi menangkap defect nyata yang sweep per-slice lewatkan, dan arah ratchet tidak pernah dilanggar (budget hanya turun: upward edges 27→24→5-terukur, facade bypass pairs 369→41-final-terverifikasi, cycles 5→3→cross-layer-zero). Telaah multi-lensa (13 lensa) terbukti bernilai: mayoritas temuan confirmed-real, hanya sedikit false-positive.

Yang mahal: integrasi seri memakan waktu — 27 konflik semantik di batch ports karena dua worker paralel memigrasi konsumen yang sama dengan intent berbeda. Pelajaran: untuk pekerjaan yang menyentuh konsumen luas, sequencing mengalahkan paralelisme. Koreksi hygiene vocabulary datang terlambat — seharusnya diterapkan dari commit pertama, bukan di-scrub belakangan.

Risiko yang tersisa pasca-penutupan: (1) batch ports/package-split adalah perubahan terdalam — blast radius termitigasi state roundtrip suites + CI tiga platform + broad sweep 13.500; (2) evidence-quality measurement SELESAI dengan angka nyata (§12b) — keputusan arahnya ada di owner; (3) 53 modul census >500 LOC tetap grandfathered — penyusutan lebih lanjut adalah pekerjaan struktural opsional berikutnya.

## 15. Penutup (final)

### Rekonsiliasi nothing-dropped

~150 temuan dari 13 lensa + 8 temuan lapangan — seluruhnya dipetakan di `amussis-execution-reconciliation.md` dengan status per-baris final. Yang tersisa bukan drop melainkan keputusan owner: (1) subjective-scan gating (§12) dengan rekomendasi `--mechanical-only` sebagai escape hatch terdokumentasi; (2) arah evidence-quality (§12b) dengan angka measurement sebagai dasar — kuota/reorder direkomendasikan sebagai langkah pertama; (3) rebalance bobot elegance setelah owner membaca angka pool. Ketiganya sengaja tidak diputuskan sepihak karena itu tradeoff produk, bukan teknis.

### Bukti end-to-end pada tree final

Smoke test pada shape final: scan berjalan, status menampilkan keempat skor dengan guide, `next --json` mengeluarkan canonical request `subjective_review::.::abstraction_fitness` — retirement bekerja sebagaimana dirancang; refusal retired-id exit 2 dengan teaching door. Validasi konsumen 68k LOC: blind re-review 74.5→81.5 (per-dimension cycle1→cycle2 terdokumentasi dengan HMAC blind packet).

### Yang terbukti tentang prosesnya

Ratchet culture berhasil: tidak satu pun budget dinaikkan sepanjang program; arahnya hanya turun — dan instrument baru (filesize ratchet) membayar dalam 1 jam pertama keberadaannya. Integrasi seri menangkap 3 pin vakum, facade bypass cross-slice, cycle rust, 2 defect Windows, 1 flaky-test laten (timestamp `created` — flaky by design sejak awal, tertangkap di lane Windows), dan broken-main sekali (ceiling collision — diperbaiki dalam hitungan menit dengan justifikasi per-commit). Ini argumen terkuat untuk mempertahankan instrumentasi: defect-defect itu tidak akan terlihat oleh review mata.

### Operasional lanjutan

- Dependabot akan mengusulkan update rutin — review/merge sebagai operasi biasa; frozen ci.txt closure berarti update adalah satu-pin-per-file yang terkontrol.
- Kilo review service saat ini tidak memproses repo (queued permanen) — bila pulih, temuannya ditangani sebagai follow-up biasa dengan protokol evidence-first.
- CodeQL: bila alert kembali muncul setelah refactor besar (fingerprint bergeser), evaluasi dengan evidence yang sama — conduit sinks sudah terdokumentasi justifikasinya.
- Skenario gagal-ci yang paling mungkin berikutnya: pertumbuhan modul legitimate → deliberate pin edit (prosedur sudah terdokumentasi di PR #44).

Hutang yang disadari: (1) 53 modul census >500 LOC — grandfathered dengan per-file ceilings, penyusutannya adalah pekerjaan struktural berikutnya bila owner menghendaki; (2) `engine._plan` bypass 2 pairs residual — coupling genuine intra-package, terdokumentasi; (3) evidence-quality implementation menunggu keputusan owner. Tidak ada stub, tidak ada TODO terselubung, tidak ada scope yang diam-diam menyempit.

— selesai —
