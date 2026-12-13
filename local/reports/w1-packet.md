# W1 packet — behavioral hotspot weighting (git churn × problem density)

Worktree /home/viclatez/w-w1, branch feat/1-autonomous. ABSOLUTE paths. Report to local/reports/w1-completion.md. NO PUSH — commits stay local.

## Why (research evidence)

Ranked gap #1 from SOTA research: behavioral hotspots (change frequency × complexity) are the proven prioritization signal (CodeScene; FSE'25 ACE). Amussis's git_context.py has only branch/sha/dirty — no churn. The queue ranks by score headroom only, so a hot, problem-dense file can sit behind a cold one.

## Design (architect-fixed — do not redesign)

1. **`amussis/base/git_churn.py`** (new, L0): `collect_file_churn(repo_root: Path, *, since_days: int = 90, timeout_s: float = 5.0) -> dict[str, int]` — one bounded `git -C <root> log --since=<N> days ago --name-only --pretty=format:` subprocess; parse non-empty output lines; normalize backslashes to `/`; count per path; return `{}` on ANY failure (no git, timeout, rc≠0, empty). In-process cache keyed by `(str(root), head_sha)` — head_sha from one `git rev-parse HEAD` (failure → no cache, return {}). Never raise.
2. **`amussis/engine/_work_queue/behavioral.py`** (new, L4): `behavioral_multiplier(file_path, churn, issue_counts) -> float` — `1.0 + 0.5 * churn_percentile * density_factor`, clamped [1.0, 1.5]; `churn_percentile` = rank of this file's churn within the churn distribution (0..1, ties share rank; empty churn → 0); `density_factor = min(1.0, issue_count / 5.0)`. Pure function, deterministic.
3. **Wire into `enrich_with_impact`** (engine/_work_queue/ranking.py:65): compute churn map once per call (repo root from existing project-root helper — find it), issue counts per file from state issues; for items carrying a `file` field (detail.file or item file — inspect WorkQueueItem shape), multiply the computed impact. Stamp `item["behavioral_hotspot"] = round(multiplier, 3)` only when > 1.0.
4. **No schema changes.** No score changes — queue order only. Score honesty untouched.

## Acceptance

- Unit: collect on a temp git repo (3 commits touching different files → correct counts); degradation (non-git dir → {}); multiplier bounds/determinism; percentile ties.
- Ranking effect: two items equal dimension impact, one hot file → hot first; no churn → order unchanged (fail-pre/pass-post on the effect test).
- Gates: lint, typecheck, arch (base→engine direction check), filesize (new modules ≤500), scan/queue/plan suites green, broad sweep (PIL exempt).
- Report: design decisions, exact test names, any deviation with reason.
