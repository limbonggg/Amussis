## Droid Overlay

Droid skills are installed at `.factory/skills/amussis/SKILL.md`. Droid
automatically discovers and invokes skills based on the task context,
or you can invoke directly with `/amussis`.

### Subagents

Droid supports custom droids (subagents) for parallel work. Use the `worker`
droid for delegating independent tasks — it inherits the project's tool
configuration and is ideal for parallel smell detection, file analysis,
or cross-cutting refactoring work.

### Review workflow

1. Generate the batch prompts: `amussis review --run-batches --dry-run` — it
   writes `prompts/batch-N.md` and creates `results/` under
   `.amussis/subagents/runs/<run-id>/`, and prints the run directory and
   `Blind packet:` path.
2. Launch one worker subagent per prompt file in small waves. Each reads its
   prompt and that run's blind packet, and writes its JSON result to
   `results/batch-N.raw.txt`:
   ```
   Task("worker", "review batch 1",
     prompt="Read .amussis/subagents/runs/<run-id>/prompts/batch-1.md and follow it exactly. Write ONLY the JSON result to .amussis/subagents/runs/<run-id>/results/batch-1.raw.txt.")
   ```
3. Import: `amussis review --import-run .amussis/subagents/runs/<run-id> --scan-after-import`
   — durable trusted-internal scores. A hand-merged `--import` is issues-only;
   `--manual-override` scores are provisional and reset on the next scan.

Each worker consumes the run's prompt and blind packet (not full `query.json`)
to avoid score anchoring.

### Triage workflow

The stage chain is strategize → observe → reflect → organize → enrich → sense-check, then `--complete` (commit). Strategize takes a JSON briefing and auto-confirms on record; the five later stages each need an explicit confirm.
1. For each stage (strategize → observe → reflect → organize → enrich → sense-check):
   - Get prompt: `amussis plan triage --stage-prompt <stage>`
   - Launch worker with that prompt.
   - Confirm: `amussis plan triage --confirm <stage> --attestation "<80+ chars>"`
2. Complete: ``amussis plan triage --complete --strategy "<200+ chars or `same`>"`` — its ``--attestation "<80+ chars>"`` auto-confirms organize/enrich/sense-check if you skipped their confirms

<!-- amussis-overlay: droid -->
<!-- amussis-end -->
