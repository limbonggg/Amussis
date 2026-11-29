## Claude Code Overlay

Use Claude subagents for subjective scoring work. **Do not use `--runner codex`** — use Claude subagents exclusively.

### Review workflow

Use the batch runner in dry-run mode so the tool owns the packet and prompts;
Claude subagents fill the results, and `--import-run` records them as durable
trusted-internal scores:

1. **Generate prompts**: `amussis review --run-batches --dry-run` — writes one
   prompt per investigation batch under
   `.amussis/subagents/runs/<run-id>/prompts/`, creates `results/`, and prints
   the `Run directory:`, `Blind packet:` and `Next:` lines.
2. **Launch subagents**: one Claude subagent per `prompts/batch-N.md`, in small
   waves (usually 3-5 concurrent — a run can contain 20+ batches). Each agent
   reads its prompt and that run's blind packet, inspects the repository, and
   writes ONLY its JSON result to
   `.amussis/subagents/runs/<run-id>/results/batch-N.raw.txt`.
3. **Import**: `amussis review --import-run .amussis/subagents/runs/<run-id> --scan-after-import`
   — the run directory carries the blind-packet provenance, so the import is
   durable (`trusted internal`) and the follow-up scan keeps the scores.

A hand-merged `--import merged.json` imports issues only; adding
`--manual-override --attest "..."` applies provisional scores that the next scan
resets. Use that only for a temporary look — `--import-run` is the durable path.

#### How to split work across subagents

The dry-run decides the batch layout: each `prompts/batch-N.md` names its
dimension and evidence scope, so launch one subagent per prompt file instead of
regrouping dimensions. Keep each agent context-isolated (no conversation
history, no score targets) and give it only its prompt plus the blind packet
path printed by the dry-run. If agents return empty, partial, or rate-limit-shaped
results, reduce the wave size and retry only the missing batch indexes.

### Subagent rules

1. Each agent must be context-isolated — do not pass conversation history or score targets.
2. Agents must consume this run's blind packet (not full `query.json`) to avoid score anchoring — take it from the dry-run's `Blind packet:` line or the prompt file, never from a hardcoded filename.
3. Agents write results, not repository edits: only `results/batch-N.raw.txt`.

### Triage workflow

Orchestrate triage with per-stage subagents. The stage chain is strategize → observe → reflect → organize → enrich → sense-check, then `--complete` (commit). Strategize takes a JSON briefing and auto-confirms on record; the five later stages each need an explicit confirm:
1. `amussis plan triage --run-stages --runner claude` — prints orchestrator instructions
2. For each stage (strategize → observe → reflect → organize → enrich → sense-check):
   - Get prompt: `amussis plan triage --stage-prompt <stage>`
   - Launch a subagent with that prompt
   - Verify: `amussis plan triage` (check dashboard)
   - Confirm: `amussis plan triage --confirm <stage> --attestation "<80+ chars>"`
3. Complete: ``amussis plan triage --complete --strategy "<200+ chars or `same`>"`` — its ``--attestation "<80+ chars>"`` auto-confirms organize/enrich/sense-check if you skipped their confirms

<!-- amussis-overlay: claude -->
<!-- amussis-end -->
