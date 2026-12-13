# E2 completion — hotspot explainability + semantic dedup

Branch feat/e2-autonomous, merged as 8499c6b (commits 6749dff, 3c874ce).

## Hotspot explainability
`behavioral_hotspot` (>1.0) is surfaced everywhere `next` reorders output:
full issue-item card (render.py), compact drill rows, grouped view, cluster
sample members, markdown summary suffix, and JSON cluster members. Shared
guard `behavioral_hotspot_multiplier()` + `behavioral_hotspot_note()`/
`behavioral_hotspot_tag()` in render_support.py. Pins cover present/absent
on every surface.

## Semantic dedup
`importing/cross_dimension_duplicates.py`: summaries normalized (lowercase,
non-alphanumeric split, stopword removal, naive stemming with doubled-s
guard) and compared as max(token-set Jaccard, SequenceMatcher ratio) at
0.85. Warn-only, same-file, cross-dimension contract unchanged; fingerprint
exclusion untouched (zero disposition effect).

## Gates
lint/typecheck/arch/ratchets pass; adjacent suites (intelligence, review,
commands, narrative, plan) 5,935 passed; broad sweep at the time 13,633
passed with only the pre-existing PIL/font scorecard failure.
