# Deployment readiness assessment — Amussis untuk bractea (agent baru)

**Tanggal:** 2026-12-11 (v1) · **diperbarui 2026-12-12 (v2)** · **Basis:** v1 + siklus live bractea penuh + program perbaikan 13-lensa · **Main target:** main @e3e9a58 atau lebih baru — seluruh konsolidasi + batch struktural sudah merged

## Verdict ringkas

**READY dengan catatan operasional** — end-to-end lifecycle terverifikasi bekerja pada fixture production-mirror bractea nyata, defect major yang ditemukan sudah diperbaiki dalam batch ini, dan dokumentasi SKILL.md koheren dengan implementasi. Bukan ready tanpa syarat: ada karakteristik operasional yang harus dipahami agent deployment (lihat §4).

## 1. Yang terverifikasi bekerja end-to-end (evidence, bukan asumsi)

Divalidasi pada fixture berbentuk bractea-main nyata (141 tracked files, 14 crates, 90 .rs/60,7k LOC):

- **Lifecycle penuh executable**: scan → review prepare → import → workflow surfacing → triage chain → next/resolve → rescan reconciliation — 8/8 langkah tanpa defect blocker
- **Evidence seam mengalir penuh** (pertama kali diverifikasi sampai packet): `_abstractions_context` 152 wrappers/2102 sigs, 6 facades, 13 type-shapes; `_sibling_behavior_context` terisi — masuk query.json DAN blind packet; SHA/HMAC cocok exact
- **Triage chain executable**: satu chain penuh (6 stage + complete) pada tooling saat ini = 26 commands, 1 failure. Evidence friction era pre-fix adalah satuan berbeda dan tidak bisa dibandingkan langsung: 33 distinct action values di seluruh log + 16–17 retry events atas 1003 logged actions (≈8 re-run per 5 cycle + 1 enrich-batch terbuang). Yang sejenis dan bisa dibandingkan: failure/retry per cycle — arsip ≈2 per cycle vs E2E saat ini 1 per chain. Perbaikan friction terbukti empiris dalam arti itu, bukan angka tunggal
- **State integrity**: SIGKILL mid-scan → state/plan byte-identical; corrupt primary → recovery dari .bak + quarantine; concurrent commands → lock timeout bersih
- **Suspect guard, completion authority, scan_excluded→excluded promotion, wontfix strict/lenient split** — semua benar
- **Windows**: 13013 passed CI — lintas-platform bukan risiko

## 2. Defect yang diperbaiki batch ini (PR30/31/32)

| Defect | Severity | Status |
|---|---|---|
| E2E-D1 reflect/organize ledger contradiction — exit 3 on correct work, first-cycle blocker | major | PR31 |
| ScanQual-D1 clean-zero never auto-resolves — strict charged for fixed code | major | PR32 |
| E2E-D2 bogus packet-sha silently passes + clobbers coverage | major | PR30 |
| Forensics-F2 cluster_update log content-free — observability blind, enrich gate gameable | major | PR30 |

## 2b. batch 4 — product hardening (PR33/34/35, merged 2026-12-12)

| Perubahan | Evidence |
|---|---|
| **Rustdoc consolidation** — satu `cargo doc --workspace` menggantikan fanout per-package (scope whole-workspace) | terukur −29% cold / −92% warm pada 12-crate; entry set identik di 5 bentuk fixture; attribution per-package dipertahankan via package_id |
| **Rustdoc phase budget** `AMUSSIS_RUSTDOC_PHASE_TIMEOUT_SECONDS` (default 600s) — worst case lama 120s×N tak terbatas | kill → reduced coverage jujur, bukan crash/silence |
| **jscpd warm npx** skip registry re-check (0,30→0,20s); cold download tak berubah | prefetch sudah menutupi sebagian besar eksposur di bractea-scale |
| **D5 fixed** — degraded tree-sitter kini tercatat `reduced` dengan reason+remediation, bukan full/1.0 | probe firsthand: reduced/0.0 persisted tanpa extras |
| **D4 fixed** — headline strict/overall dihitung atas full known-open inventory; narrowing memprint disclosure | 86,3→88,8 inflation dieliminasi; headline 89,5 unchanged pada narrowed rescan |
| **Workflow observability** — `command_attempt` events + `amussis dev workflow` metrics | produk kini mengukur friction-nya sendiri; 5 hardening hole dari review ditutup (dangling symlink, lock sidecar, trust gate parse-path, phantom command, boundary double-count, lock-warning noise) |

## 3. Keputusan desain yang sudah final (evidence-backed)

**W4 enforcement: NO hard gate** — counterfactual analysis atas 1374-entry execution log nyata: hard triage-gate akan memblokir 90–222 issue produktif (23–57% resolves) dan mencegah hampir tidak ada hal buruk. Soft-strong enforcement (surfacing + banners + ordering) adalah model final. (`w4-enforcement-criteria.md` VERDICT section)

## 3b. Update v2 — apa yang berubah oleh siklus live + program perbaikan

Validasi lapangan sesungguhnya (2 siklus penuh di bractea, 910 cargo tests hijau di branch implementor) menemukan defect yang fixture-mirror tidak tangkap — semuanya kini diperbaiki di konsolidasi:

| Temuan lapangan | Root cause terbukti | Status |
|---|---|---|
| D-reset: perbaikan subjective cycle-2 hilang | importer tidak punya alias `scores` — payload diam-diam terdegradasi ke issues-only | FIXED + pin e2e bentuk payload persis |
| D-loop: 108 blocked resolves/cycle, mini-triage respawn | backlog reopen id already-resolved + injeksi triage penuh tiap batch kecil | FIXED: filter resolved + defer tracker berbatas (eskalasi 3-scan/7-hari); focus relaxation menambah escape in-product |
| D-detector: suppressions justified terbatalkan | forced `-W clippy::cargo` meng-override `[lints]` proyek | FIXED: de-force pedantic/cargo/restriction |
| Friksi format triage/import | kontrak string rapuh, error tidak mengajar | FIXED: alias normalization + refusal keras dengan bentuk kanonik |
| QUARANTINED score-free | status baru tak masuk FAILURE_STATUSES | FIXED: charged semua mode |
| jscpd Windows | `start_new_session` raise di Windows CPython | FIXED: spawn platform-correct |

Catatan operasional v1 di bawah tetap berlaku kecuali yang dikoreksi di sini.

### Koreksi/tambahan operasional v2

1. **Subjective dimensions bukan queue work lagi** — jangan `plan resolve subjective::<dim>`: refusal exit 2 dengan teaching door. Dimensi diselesaikan lewat re-review import (`review --prepare --dimensions X` → import). Dimension health terlihat di `status`.
2. **Preflight expiry path** — queue berisi hanya stale re-review + provisional expiry pending boleh plain rescan; queue apapun selain itu tetap memblokir. `--force-rescan` tetap pintu attest untuk sisanya.
3. **Focus guard intra-cluster** — anggota focused cluster boleh resolve dalam urutan apapun; friksi 108-blokir/cycle punya escape in-product sekarang.
4. **Duplication detection di Windows** — jscpd spawn diperbaiki untuk Windows (raw command-line shim); failure warning kini membawa alasan — jika warning muncul di log scan Windows, bacalah alasannya daripada menebak.
5. **Temporal surfaces** — `next`/queue menandai item reopened vs never-resolved; `status` menyebutkan skor per-scan-T + berapa fix tercatat sejak itu — jangan anggap angka frozen, rescan untuk verifikasi.
6. **Harness-control integrations tidak ada** — hermes/transition_messages/directives dihapus total; SKILL.md satu-satunya paradigma. Config lama ditoleransi dengan catatan stderr, tidak berfungsi.

## 4. Catatan operasional untuk agent deployment — WAJIB dipahami

1. **Scan cost pada workspace rust besar**: cold scan fixture 62s (clippy pedantic dominates). Rustdoc sudah dikonsolidasi + dibudget (batch 4); clippy/check tetap dibatasi per-invocation `AMUSSIS_RUST_TOOL_TIMEOUT` (120s default) — satu warm-rescan under-load pernah 805s karena clippy membakar timeout yang dinaikkan operator; jalankan scan saat machine tidak penuh, atau turunkan timeout via env. Tidak ada budget tingkat-scan penuh (backlog).
2. **Clippy pedantic noise ratio tinggi** pada korpus nyata: 547/824 open di fixture adalah clippy — clustering per-lint (26 clusters) ada untuk ini; gunakan triage untuk batching, jangan resolve satu-satu.
3. **Triage chain memerlukan disiplin format**: `--report-file` adalah jalur reliable untuk laporan panjang; attestations 80+ chars dengan nama dimensi/cluster — SKILL.md §2 mendokumentasikan exact.
4. **Import contract intricate**: blind packet SHA wajib `reviewed_packet.packet_sha256`; validate sekarang refuse identity bogus (exit 2). HMAC path (`AMUSSIS_REVIEW_ANCHOR_KEY`) adalah trusted path — set di environment operator, bukan repo.
5. **Subagent batchs 3-5** untuk review batches — jangan parallel 20+ (quota exhaustion → empty reviews).
6. **Phase machine auto-flips ke execute pada import** — surfacing batch-2 membuatnya visible (TRIAGE PENDING banner), tapi agent harus paham triage tetap wajib sebelum resolve review items; gate akan refuse (exit 3) bila belum.

## 5. Roadmap sisa (bukan blocker, urutan prioritas architect)

1. Full-scan time budget lintas-phase (rustdoc sudah; clippy/check belum) — perf, design-level
2. jscpd cold-start caching (cold download 1,7–4,5s; warm sudah dioptimalkan batch 4)
3. resolution_kind backfill untuk historical items
4. Minor UX polish: EDQUOT traceback, BrokenPipe handling, phase timing visibility
5. Idempotent-resolve protection (satu-satunya hard-rule murah dari forensik)
6. cargo_error derivation dari clippy output (hemat satu invocation; butuh D2 dedupe care)
## 5b. Known limitations yang belum diperbaiki (agent AKAN menemuinya — baca sebelum deploy)

**D4 dan D5 sudah DIPERBAIKI di batch 4** (lihat §2b) — tidak lagi limitations.

1. **AutoResolve residual [minor] generic-plugin first-scan clean-zero.** Untuk plugin non-Rust, scan pertama yang langsung clean-zero belum auto-resolve karena generic factory tidak mengirim `{detector: 0}` authoritative pada potential==0; heuristic merge butuh satu inventory sebelumnya. Bractea = rust → tidak terdampak; relevan hanya bila nanti scan polyglot. Filed ke roadmap.
2. **ScanQual-D2 [minor] satu rustc diagnostic bisa triple-counted** (cargo_error + clippy_warning + rustdoc_warning) — noise statistik, tidak mengubah workflow.
3. **ScanQual-D3 remainder [minor] strict/verified tick-down paradox** sebagian besar terperbaiki PR32; sisa kasus edge didokumentasikan di scan-quality report.
4. **Rustdoc consolidation scope rule [minor]** — subset-scope scan (member/crates-subdir) tetap memakai loop per-package (correctness scoping); konsolidasi hanya whole-workspace. Ekspektasi perf berbeda antar mode.

## 6. Deployment runbook ringkas untuk bractea v2

```bash
# 1. install/upgrade
pip install --upgrade "amussis[full] @ git+https://github.com/limbonggg/Amussis.git"
# verify behavioral: amussis next harus menampilkan Phase line (versi hardcoded 0.1.1)

# 2. di clone bractea, branch khusus
git checkout -b amussis/code-health
export AMUSSIS_AGENT=1
export AMUSSIS_REVIEW_ANCHOR_KEY="<32+ chars, operator env — jangan di repo>"

# 3. cycle pertama
amussis scan                 # cold ~1-2 menit di bractea-scale; jangan parallel load
amussis review --prepare     # 5s; catat blind packet SHA
# review batches oleh subagent batchs 3-5 → satu issues.json
amussis review --import issues.json --validate-import  # validate dulu
amussis review --import issues.json --scan-after-import

# 4. triage — WAJIB sebelum resolve review items
amussis plan triage --show-requirements
# ... chain per SKILL.md §2; --report-file untuk laporan panjang

# 5. execute loop — amussis next, fix, resolve, commit-log record

# 6. rescan di batas cycle — bukan mid-queue
```

Anchors: `SKILL.md` v32 adalah dokumen agent-facing authoritative; friction chain sudah diperbaiki — bila agent gagal format berulang di satu stage, baca `--stage-prompt <stage>` daripada retry buta.

### Tambahan v2 final — perubahan struktural yang memengaruhi operasi

Tidak ada perubahan kontrak CLI/state dari batch struktural — narrow ports, facade migrations, dan package splits murni internal. Satu-satunya hal yang perlu diketahui: modul ukuran kini di-ratchet (500 LOC, 55-file census grandfathered dengan per-file ceilings) — relevan hanya untuk development Amussis sendiri, bukan operasi di bractea.

Skor strict penjelasan singkat untuk operator baru: overall=lenient, objective=mechanical saja, strict=menghukum wontfix, verified=hanya mengkredit fix yang terkonfirmasi scan. Keempatnya tampil di status — jangan bandingkan lintas definisi.
