# E2 packet — hotspot explainability in `next` + semantic dedup tokens

Worktree /home/viclatez/w-e2, branch feat/e2-explain-dedup (create off local main HEAD). ABSOLUTE paths. Report to local/reports/e2-completion.md. NO PUSH.

## Part 1 — surface behavioral_hotspot in `next`

Queue items now carry `behavioral_hotspot: float` (>1.0 only) stamped by enrich_with_impact. The `next` command should explain WHY an item ranks early when the boost applies: a short line like "Behavioral hotspot: frequently-changed file with several open findings (1.32x priority)". Inspect `app/commands/next/output.py` for the coaching/explanation surface; add the line only when the stamp exists, keep formatting consistent with existing coaching lines. Tests: rendered when stamped; absent when not; content stable.

## Part 2 — semantic dedup: normalized-token similarity (warn-only stays)

`importing/cross_dimension_duplicates.py` compares summaries by raw token-set Jaccard at 0.9 — paraphrase misses. Improve recall conservatively:
- Normalize tokens: lowercase, split on non-alphanumerics, drop stopwords (small fixed set), strip simple plural/verb suffixes (naive stem: trailing 's', 'es', 'ed', 'ing' with a min-stem length guard).
- Similarity: max(token-set Jaccard, difflib.SequenceMatcher ratio on normalized joined text) with threshold 0.85.
- Keep the same-file + cross-dimension + warn-only contract, fingerprint exclusion intact, zero disposition effect.
- Tests: paraphrase pair (same meaning, different words) now flagged; unrelated pair not flagged; existing exact-duplicate pins still pass; threshold boundary tests. Include a false-positive guard test: two different issues on the same file with shared boilerplate words must NOT flag.

## Acceptance

Gates: lint, typecheck, arch, filesize, next/import/review suites, broad sweep (PIL exempt). Report with exact test names.
