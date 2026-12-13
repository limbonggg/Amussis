# Laporan penutup — program otonom Amussis (2026-12-13)

Peran: Senior Architect. Kontrol penuh, keputusan di tangan arsitek. Semua
pekerjaan di local main (tidak push/PR sesuai instruksi saat owner AFK).

## 1. Yang dibangun dan sudah merge ke local main

| Commit | Isi |
|---|---|
| d9dd783 | Behavioral hotspot weighting: item file yang sering churn di git + punya beberapa open issue naik prioritas (boost 1.5x bounded; skor tidak berubah; degrade netral tanpa git) |
| 6189e04 + 360bb9d | `amussis export --format sarif`: SARIF 2.1.0 untuk code-scanning; sentinel `file="."`/blank detector tidak lagi menghasilkan artifact URI rusak; `--output` menolak overwrite (exit 2) |
| 061897f | Detektor `satd`: TODO/FIXME/HACK/XXX di konteks komentar, masuk Code quality; live-proof 2 file → 2 findings |
| c9906e8 | CHANGELOG untuk SATD + behavioral ranking |
| 8499c6b | `next` menjelaskan boost hotspot di semua surface (card, compact, grouped, cluster sample, markdown, JSON) + dedup lintas dimensi dengan token ternormalisasi (stopword + stem + SequenceMatcher, warn-only) |
| d278964 | Evidence protection: file yang membawa open finding milik suatu dimensi dipromosikan di atas quota cut (pool boundary utuh, disclosure jujur) + scorer `contract_coherence` memakai sinyal rubric sendiri (Jaccard vs abstraction 1.000 → 0.667 di pool skala Django) |
| 1114346 | Runner attested-external harness-agnostic (trust dari HMAC+SHA+blind+attestation, bukan nama harness) + framework spec getters self-heal + SKILL.md v41 (runner rule, export/satd one-liners, stamp sinkron) |
| 3275f1a | 4 false-negative detektor auth TS: multi-handler (semua handler dicek), korelasi fallback (branch ↔ binding await + denial di dalam branch, throw dihitung), masking non-code dengan offset terjaga, RLS security_invoker terikat nama view. Plus regresi ekstra: expression-body handler, default-param braces, braceless multi-line denial, line-number stability. 48 pin, split ke `auth_scope.py` (418+226 baris) |

Setiap workstream diverifikasi arsitek secara independen (test dijalankan
ulang, fail-pre/pass-post dicek, live fixture diuji) sebelum merge.

## 2. Dogfood loop penuh — 20 dimensi pada Amussis sendiri

- Copy /tmp/dogfood-scan (1.9K file, 437K LOC) → scan → review --prepare
  (blind packet + HMAC anchor) → 20 reviewer eksternal (1 per dimensi,
  evidence list terkurasi 7-25 file) → import 2 payload → status.
- Hasil: 116 temuan dengan file:line; skor subjektif 58-91; strict gabungan
  turun dari 98.0 (mechanical) ke 79.2 — penurunan jujur karena kualitas
  subjektif memang di bawah mechanical.
- Detail: `local/reports/dogfood-review-findings.md`.

Temuan dogfood yang langsung dieksekusi: runner allowlist, registry
self-heal, 4 bug detektor auth TS. Temuan lain masuk backlog di laporan
dogfood (jscpd version pin, hook bootstrap re-run, trust memo stale,
verify_disappeared monolith, parse.py pipeline, dll).

## 3. Keputusan arsitek yang diambil

1. **Packet dogfood adalah snapshot commit** — 19 review dipertahankan pada
   packet lama; hanya contract_coherence di-respawn pada packet fresh karena
   scorer-nya baru berubah. Re-prepare total akan menginvalidasi provenance
   19 review lain.
2. **Runner allowlist = pelanggaran stance** — dihapus; trust tidak boleh
   bergantung pada nama harness (SKILL.md satu-satunya paradigma integrasi).
3. **Registry self-heal** — hazard laten (caller produksi aman), tetap
   diperbaiki karena murah + pin.
4. **TS auth detector** — 4 temuan diverifikasi manual lalu didelegasikan
   dengan pin per temuan; bukan sekadar "reviewer bilang".
5. **Tidak push/PR** — instruksi owner: saat AFK tetap di main.

## 4. Verifikasi (snapshot pasca-TS; angka final ada di §7)

- Broad sweep pada snapshot pasca-TS (3275f1a): **13.693 passed, 20 skipped,
  1 failed** = PIL/font scorecard (pre-existing environmental, exempt;
  terbukti fail juga di baseline). Angka ini digantikan sweep final di §7
  (13.733 passed, 632 file mypy) setelah wave 3.
- Flaky teridentifikasi: `test_mask_string_literals_throughput_beats_reference`
  (file test sudah ada sebelum program ini — commit 550ca2e) gagal 2/4 run
  saat CPU contention (3 worker paralel); lulus terisolasi — pre-existing,
  tidak difix (di luar scope), dicatat.
- Gates per commit: lint, typecheck (629 file), arch (60), filesize ratchet,
  review suite 1,412, TS suite (worker).

## 5. Backlog awal (status per penutupan — lihat §7/§8 untuk eksekusi)

1. ~~jscpd lokal: probe versi~~ — **DONE** (e237a17: probe versi, warn saat
   beda major/minor dari pin npx; binary yang dipakai tidak berubah).
2. ~~Hook bootstrap re-run tiap miss~~ — **DONE** (5bcf80f: sekali per epoch
   registry, failure replay pesan asli, clear re-arm).
3. ~~`_REPO_ROOT_CACHE` fingerprint~~ — **DONE** (5bcf80f: fingerprint git
   termasuk ancestor repo).
4. Refactor `verify_disappeared` + `upsert_issues` — **OPEN, pindah ke §8**
   (blast radius merge/state; butuh desain + matriks invarian).
5. ~~`parse.py` pipeline truncation idiom~~ — **STALE/DONE**:
   `_truncate_context_text` sudah ada sejak 720bd78; klaim review dogfood
   sudah usang.
6. Scoring sinyal baru untuk dimensi 58-65 (package_organization,
   high_level_elegance) — **OPEN, pindah ke §8** (desain, bukan quick fix).

### Residual terverifikasi detektor auth TS (dari ts-security-completion.md, verbatim)

- Auth binding window 240 karakter ke belakang dari lookup token dengan
  statement-boundary guard; assignment multi-baris eksotis di luar window
  degrade ke "flagged" (arah aman).
- SQL: string literal `security_invoker = true` di dalam body view masih
  dihitung sebagai clause; CREATE VIEW tanpa nama terparse di-flag.
- Nested-scope blanking mencakup function declaration, arrow (block/
  expression), dan method/getter/setter/class shorthand via `_METHOD_BODY_RE`
  pada raw source (termasuk nama ter-quote); keyword control-flow
  (`if`/`for`/`while`/`switch`/`catch`/`with`) dikecualikan agar block-nya
  tetap scope handler. Method dengan nama komputasi atau generator degrade
  ke pencarian full body (perilaku pre-fix), bukan blanking kode tak terkait.

## 6. Status akhir (snapshot awal; status final di §7-§8)

Local main hijau (kecuali PIL environmental + satu timing test flaky di
bawah beban paralel). Tidak ada pekerjaan yang setengah jadi yang
ditinggal: semua workstream selesai, terverifikasi, dan terdokumentasi.
Repo siap untuk push/PR kapan pun owner memutuskan.

Laporan terkait:
- `local/reports/dogfood-review-findings.md` — 20 dimensi, 116 temuan, skor.
- `local/reports/ts-security-completion.md` — detail fix detektor auth.
- `local/reports/e1-completion.md` — evidence protection + contract scorer.
- `local/reports/e2-completion.md` — hotspot display + semantic dedup.
- `local/reports/w1-completion.md`, `w2-completion.md`, `w3-completion.md`.

## 7. Wave 3 — temuan dogfood terverifikasi (pass lanjutan)

Setelah laporan awal, temuan dogfood yang tersisa diverifikasi ulang satu per
satu terhadap main (beberapa klaim review ternyata stale — mis. file
`completion_policy` yang sudah direfactor, konstanta registry yang sudah
difix pre-dogfood). Yang terverifikasi dieksekusi paralel (4 workstream,
file disjoint) + beberapa fix langsung oleh arsitek:

| Commit | Isi |
|---|---|
| 7112102 | Satu renderer briefing-box untuk reflect+organize (duplikasi verbatim, output identik) |
| a2852d3 | next/subjective: forwarder pass-through dihapus, seam monkeypatch dipindah ke nama nyata; `__all__` autofix tidak lagi mengekspor private registry; zone show satu nama untuk overrides |
| 1ffada8 | `iter_typescript_sources` → `list_typescript_sources` (mengembalikan list) |
| e05c525 | Disjunct subsumed di phase derivation dihapus (+pin equivalence matrix), wrapper discovery meneruskan runtime langsung, commit-log record tidak lagi mengembalikan bool selalu-True, parameter `backlog_clippy` mati dihapus, private name keluar dari `__all__` triage, docstring review facade jujur |
| e237a17 | Observability: fallback config/defer/scoring/plan-load yang senyap kini log nilai yang dibuang (sekali per key/value, sentinel absen tetap senyap); probe versi jscpd lokal vs pin npx (warn saja, binary tidak berubah) |
| 5bcf80f | Init-coupling: bootstrap bahasa sekali per epoch registry (failure replay pesan asli, clear re-arm), capability tree-sitter probe import nyata + unknown ≠ absent, cache script-language dibatasi + reset seam, memo containment operator divalidasi fingerprint git termasuk ancestor |
| 39521da | Type annotations: Any alias/cast dihapus (StateModel/WorkQueueItem/ScoreSnapshot/Cluster), decision disposition tak dikenal kini **fail-closed** (refuse organize exit 3 dengan pesan aksi) — koreksi arah dari draft worker yang fail-open |
| 4735c3d | `update_defer_state` → `next_defer_state` (pure), forwarder LangConfig mati dihapus, docstring ConfigView (container shared read-only), zone_show `-> None` + `__all__` |
| 50a381e | CHANGELOG untuk perilaku user-visible wave 3 |
| (pass final) | ConfigView: egress `__getitem__`/`as_mapping`/`_typed` kini menyalin container mutable (mutasi tidak bocor ke view); probe tree-sitter dipecah ke `treesitter_probe.py` dengan reset seam pada registry clear (host yang menjadi importable setelah reset diprobe ulang, bukan unknown selamanya) |

Verifikasi final: broad sweep **13.733 passed, 20 skipped, 1 failed** (PIL/font
pre-existing environmental); lint, mypy 632 file, arch, filesize ratchet
(baseline hanya menyusut: operator 681→650, source 772→751, dll) semuanya
hijau. Self-scan end-to-end pada copy repo: mechanical **98.0**, detektor SATD
baru memicu **24 temuan** nyata (TODO/FIXME), loop scan→next berfungsi.

## 8. Backlog design (butuh pass khusus, bukan autonomous quick fix)

- `verify_disappeared` (~262 baris, 14 parameter) dan `upsert_issues`
  (~296 baris) di `engine/_state/merge_issues.py`: monolith dengan
  duplikasi stamping; blast radius merge/state — butuh desain + matriks tes
  invarian sebelum split.
- Reorganisasi package (dimensi package_organization 58): direktori flat
  13-19 modul; keputusan struktur produk, bukan perbaikan mekanis.
- `usable_plan` rename (nama ambigu; 2 call site) dan split
  `ensure_stage_is_confirmable` (guard vs predicate, 16 call site):
  ditolak pass ini — churn > nilai, docstring sudah eksplisit.
