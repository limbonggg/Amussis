# Dogfood review — 20 dimensi pada codebase Amussis sendiri

Tanggal: 2026-12-13. Metode: scan copy di /tmp/dogfood-scan → `review --prepare`
(blind packet + anchor) → 20 reviewer eksternal (satu per dimensi, evidence
list terkurasi) → import 2 payload (19 dim join packet lama; contract_coherence
join packet fresh pasca-perubahan scorer) → `status`.

## Hasil skor

| Dimensi | Score | Strict | Findings |
|---|---|---|---|
| abstraction_fitness | 81 | 75 | 6 |
| ai_generated_debt | 82 | 75 | 3 |
| api_surface_coherence | 78 | 68 | 7 |
| authorization_consistency | 63 | 54 | 4 |
| contract_coherence | 81 | 73 | 4 |
| convention_outlier | 83 | 77 | 7 |
| cross_module_architecture | 65 | 59 | 6 |
| dependency_health | 69 | 57 | 4 |
| design_coherence | 78 | 70 | 12 |
| error_consistency | 85 | 78 | 5 |
| high_level_elegance | 64 | 50 | 7 |
| incomplete_migration | 88 | 82 | 0 |
| initialization_coupling | 78 | 66 | 6 |
| logic_clarity | 91 | 88 | 2 |
| low_level_elegance | 71 | 62 | 8 |
| mid_level_elegance | 67 | 59 | 7 |
| naming_quality | 83 | 77 | 8 |
| package_organization | 58 | 52 | 7 |
| test_strategy | 82 | 74 | 4 |
| type_safety | 74 | 68 | 9 |

Strict gabungan setelah import: 79.2 (plan start 98.0 mechanical) — skor turun
jujur karena dimensi subjektif berada di 58-91, di bawah mechanical 97-99.

## Temuan bernilai tinggi (diverifikasi arsitek, langsung dieksekusi)

1. **Runner allowlist harness-specific** (`ATTESTED_EXTERNAL_RUNNERS={"claude"}`,
   prepare menulis runner "claude"): melanggar stance skill-only/harness-agnostic.
   FIXED: validasi token runner generik; trust dari HMAC+SHA+blind+attestation;
   prepare menulis "external". Commit 1114346.
2. **Framework spec getters skip builtin load**: `get_framework_spec`/
   `list_framework_specs` sebelum extensions query melihat registry kosong.
   FIXED: self-heal + pin fail-pre/pass-post. Commit 1114346.
3. **TS security detector — 4 false-negative paths** (authorization_consistency):
   first-handler-only auth check; fallback tak terkorelasi; pencarian di raw
   source (komentar/string); RLS security_invoker window name-blind.
   → workstream fix/ts-auth-detector (worker) + pin per temuan.
4. **jscpd lokal tidak dipin versinya** vs npx pin 5.4.3 — kandidat fix lanjutan.
5. **Hook bootstrap re-runs entrypoint tiap resolve miss** — kandidat fix lanjutan.
6. **Trust memo stale across dir repurpose** (operator.py `_REPO_ROOT_CACHE`) —
   security-adjacent; kandidat fix lanjutan.
7. **verify_disappeared monolith + duplicated stamping** (merge_issues.py) —
   refactor besar; kandidat program berikutnya.
8. **parse.py pipeline truncation idiom 3x** — refactor kecil.

## Catatan proses

- Satu reviewer (contract_coherence) di-respawn pada packet fresh setelah
  perubahan scorer; 19 dimensi lain tetap valid pada snapshot packet lama
  (file yang berubah tidak ada di evidence list mereka).
- Payload import memerlukan dimension_judgment + dimension_notes
  (issues_preventing_higher_score untuk skor >85) — contract terdokumentasi
  di feedback_contract.py.
- `--attested-external` kini harness-agnostic (lihat #1); dogfood import
  memakai `--operator-attested` karena packet lama tersuperseded.

## Kesimpulan

Loop penuh `scan → review → import → status` bekerja end-to-end pada codebase
1.9K file/437K LOC, menghasilkan 116 temuan dengan file:line dan skor yang
konsisten dengan scorecard. Temuan reviewer tentang produk itu sendiri
(detektor auth, trust gate, boot-order) adalah bukti nilai produk pada
kodebase nyata — bukan sekadar fixture.
