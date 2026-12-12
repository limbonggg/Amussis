"""Internal plan implementation package (not a public import surface).

This package owns plan internals, organized by domain subpackage. Callers
should route through focused public facades where they exist (for example
``engine.plan_state``, ``engine.plan_ops``, ``engine.plan_triage``) instead
of treating this package as a generic grab-bag.

Subpackages:
- schema: plan schema constants, skip policy, defaults, repair, validation,
  and the version-migration ladder
- operations: queue/skip/cluster/meta/lifecycle mutations, promoted IDs,
  commit tracking, step parsing/completion, and workflow resolution;
  ``cluster/`` owns cluster membership, semantics, generation strategy, and
  the auto-clustering sync pipeline
- lifecycle: display-phase derivation (facade-exempt by design), coarse
  plan/execute mode, and persisted refresh-state markers
- persistence: plan document load/save — locking, validated load with
  protection salvage, quarantine/backup rotation, atomic write door
- policy: subjective/stale/project policy helpers and execution constraints
- sync: post-scan and review-import reconciliation (door + supersession
  core), queue/workflow/triage sync policy, and the reconcile pipeline
- triage: whole-plan triage implementation + staged triage playbook

There are no other modules at this level by design: every domain file lives
in the subpackage that owns it.
"""
