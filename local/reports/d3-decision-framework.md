# D3 decision framework — evidence-triggered, not pre-decided

## Fakta yang sudah benar (koreksi atas penyampaian awal)

- Komposisi pool eleganza: high 22 + mid 22 + low 12 + design_coherence 10 = 66/123 ≈ 53.7% dari configured weight total. Bukan "abstraction_fitness + low + high" seperti penyampaian awal — itu salah kutip.
- SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL=123 adalah constant pin-tested; per-row persisted configured_weight ada di state; tidak ada machinery versioning khusus weights.
- Coherence display/math sudah diperbaiki (PR #48): collapse kini weighted + placeholder-aware.

## Decision tree dengan data (setelah measurement re-run)

CASE A — overlap turun drastis (target tercapai) DAN dedup-warning count rendah:
→ Multi-counting structurally mitigated. D3 tidak dilakukan. Dokumentasikan: bobot tetap, rationale = evidence differentiation membuat penilaian independen meaningful.

CASE B — overlap turun TAPI dedup-warning count tinggi (reviewer independen tetap menandai hal sama):
→ Dimensi memang redundant secara empiris, bukan hanya karena evidence shared. Opsi: group-cap sebagai satu entitas scoring (bukan hapus dimensi — mandate D-A tetap). Desain cap: eleganza-trio berkontribusi sebagai grup dengan weight max(combined) bukan sum. Butuh migrasi: weight total berubah → versioning debt → pin test update + justification.

CASE C — overlap tidak turun (ranking signals lemah):
→ D2 insufficient; perkuat ranking atau reconsider. D3 premature.

## Prinsip apapun casenya

- Tidak ada perubahan bobot tanpa migrasi terdokumentasi + pins + CHANGELOG + disclosure ke user bahwa skor subjective tidak comparable lintas perubahan.
- Score honesty: discontinuity harus terlihat (score_version stamp?), bukan silent shift.
