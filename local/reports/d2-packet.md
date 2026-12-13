# D2 packet — evidence discrimination + duplicate visibility + auth collector gap

Worktree fresh off main, branch feat/evidence-discrimination. ABSOLUTE paths. Report to local/reports/d2-completion.md.

## Context (recon facts, verified)

- `attach_evidence_manifest` (prepare_batches_builders.py:144) is the single choke point. Family = `_DIMENSION_FILE_MAPPING[dimension]`; all dims in one family receive the IDENTICAL collector output. Cap 100 tail-truncates; collectors emit strongest-first.
- Measured harm: 5-6 dims get byte-identical evidence (54 files, 100% shared); on small repos 67% of the codebase goes to each reviewer; cross-dim Jaccard up to 0.455. Frozen baseline at local/reports/evidence-baseline-frozen.md.
- complexity hotspots carry composite scores upstream (context_holistic/clusters/complexity.py — loc/100+complexity+components*3+monsters*10, top-20).
- authorization_consistency → authorization family; `_authorization_files` (collectors_structure.py:40-105) keys on route/service-role/RLS paths and IGNORES auth_patterns — on corpora without web routes it returns empty even when auth signals exist.
- merge_decision dimension gate is LOAD-BEARING: never auto-merge/auto-resolve across dimensions (completion authority invariant).

## Item 1 — per-dimension ranking + quota

Design constraints (architect-decided):
- Rerank WITHIN the family collector output at the choke point — no new files enter, no files leave the pool except via quota.
- Differentiation requires quota < typical family output; implement per-dimension quota SMALLER than cap-100 (propose the number with justification from the baseline measurement; the after-measurement must prove overlap reduction). Keep evidence_files_truncated honest (it must measure pool-minus-emitted, not cap-minus-emitted).
- Dimension-specific ranking signal: derive from data already in the scan state / holistic ctx (complexity hotspot scores, file roles, zone, import structure). Do NOT invent per-dimension collectors — one ranking pass over the shared pool with a per-dimension scoring function. The scoring functions must be justified per dimension from what the rubric actually judges (read the rubric prompts in review_data or dimension metadata).
- Deterministic: same inputs → same ordering (stable sort, tie-break by path).
- Dimensions absent from ranking config fall back to family order — never worse than today.

## Item 2 — warn-only cross-dimension duplicate visibility

- At review import: when two or more dimensions produce findings on the SAME FILE with high summary similarity, annotate each imported finding with informational metadata (e.g. `cross_dimension_flags: [dim1, dim2]`) and print a summary count in the import output. ZERO disposition effect: no auto-resolve, no merge, no score path change. Similarity threshold must be conservative (exact-or-near-exact normalized summary); document false-positive reasoning.
- Never touch merge_decision's dimension gate.

## Item 3 — authorization_consistency collector gap

- Extend `_authorization_files` so auth_pattern-bearing files enter evidence when the route/service-role corpus is absent or thin. Preserve the existing caps/filters discipline (gap+sibling caps, is_auth_runtime_path). If truly nothing auth exists, empty stays honest.

## Acceptance

- After-measurement on the same fixture protocol (pytest-src clone): dims-with-identical-evidence drops from 5-6 toward 0-1; max cross-family Jaccard measurably below 0.455; per-dim unique-file share > 0. Include the exact reproduction commands + numbers table in the report (same method as evidence-quality-measurement.md).
- auth collector: fixture with auth patterns but no web routes yields non-empty authorization evidence.
- import annotation visible on a synthetic two-dimension duplicate fixture; merge behavior unchanged (suite green).
- prepare/review suites + broad sweep green; no behavior change to scoring.
