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

1. Run `amussis review --prepare` to generate `query.json` and this run's
   blind packet. `--prepare` prints `Blind packet: <path>`; the same path is
   stored as `query.json`'s top-level `blind_packet_path`. It is unique per
   run, so take it from that output — never assume a fixed filename.
2. Split dimensions into 3-4 batches by theme.
3. For each batch, launch a worker subagent, replacing `<blind-packet-path>`
   with the path `--prepare` published:
   ```
   Task("worker", "review batch 1",
     prompt="Score these dimensions: <list>. Read the blind packet at <blind-packet-path>. Score from code evidence only. Write results to review_batch_1.json.")
   ```
4. Merge assessments (average overlapping scores) and concatenate findings.
5. Import: `amussis review --import merged.json --manual-override --attest "Worker subagents ran blind reviews" --scan-after-import`.

Each worker must consume this run's blind packet (not full
`query.json`) to avoid score anchoring.

### Triage workflow

The stage chain is strategize → observe → reflect → organize → enrich → sense-check, then `--complete` (commit). Strategize takes a JSON briefing and auto-confirms on record; the five later stages each need an explicit confirm.
1. For each stage (strategize → observe → reflect → organize → enrich → sense-check):
   - Get prompt: `amussis plan triage --stage-prompt <stage>`
   - Launch worker with that prompt.
   - Confirm: `amussis plan triage --confirm <stage> --attestation "<80+ chars>"`
2. Complete: ``amussis plan triage --complete --strategy "<200+ chars or `same`>"`` — its ``--attestation "<80+ chars>"`` auto-confirms organize/enrich/sense-check if you skipped their confirms

<!-- amussis-overlay: droid -->
<!-- amussis-end -->
