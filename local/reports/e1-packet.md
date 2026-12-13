# E1 packet — evidence protection + contract_coherence scorer differentiation

Worktree /home/viclatez/w-e1, branch feat/e1-evidence-protection (create off local main HEAD). ABSOLUTE paths. Report to local/reports/e1-completion.md. NO PUSH.

## Part 1 — protected evidence class (from cross-harness pattern: budget by kind, protect a class)

Problem: the per-dimension quota truncates by rank score alone; a file carrying the dimension's OWN open findings can fall below the quota cut when other signals rank higher. Evidence should guarantee the dimension sees the files it already flags.

Design (architect-fixed):
- Compute once at the prepare call site (`prepare_holistic_batches.py`, `state` in scope, before `attach_evidence_manifest`): `protected_by_dimension: dict[str, set[str]]` — for each OPEN work item, dimension = `get_dimension_for_detector(detector)` display name (intelligence L5 may import engine L4), file = issue file (normalize posix). Map dimension display name → set of files.
- Pass it into `attach_evidence_manifest` (keyword-only, default None → today's behavior).
- In the builder: after `rank_evidence_for_dimension`, promote protected files that ARE in the ranked pool ahead of the quota cut (stable: protected first in rank order, then the rest). Protected files NOT in the collector pool do not enter it — the pool boundary is untouched; absence stays honest.
- If protected count exceeds quota, keep rank order among protected and disclose honestly (the existing `evidence_files_truncated` accounting must remain truthful — extend the disclosure if needed).
- Tests: protected low-rank file included; protected file not in pool not injected; no protected mapping → identical output to today (byte-identical pin); quota-exceeding protected set truncates in rank order; disclosure truthful.

## Part 2 — contract_coherence scorer differentiation (django-scale evidence: J=1.000 with abstraction_fitness)

`_score_contract_coherence` currently = `_score_type_safety + 0.5 * _score_abstraction_fitness` — on a large pool the abstraction term dominates and the two dimensions receive identical evidence (measured J=1.000 on django, 25/25 files). Give contract_coherence its own primary signals from the rubric: return/signature/docstring divergence, getter-name mutation, module-level API inconsistency, broken error contracts. Available context: `ctx.api_surface`, `ctx.errors`, `ctx.abstractions` sections — inspect what payload keys they actually carry (prepare_* collectors) and weight the dimension's own rubric signals above any borrowed term. Keep a small abstraction tiebreak if needed, but the ordering must be driven by contract-specific evidence.
- Tests: synthetic ctx where abstraction signal and contract signal point at DIFFERENT files → contract_coherence ranks the contract file first (fail-pre: today's scorer ranks the abstraction file first or ties); plus the existing ranking pins still pass.

## Acceptance

Gates: lint, typecheck, arch, filesize, intelligence/review suites, broad sweep (PIL exempt). Report with exact test names and the django fixture re-measurement if feasible (clone django depth-1 to /tmp, scan django/ subtree, prepare, recompute the pair Jaccard — PYTHONPATH=<worktree> mandatory).
