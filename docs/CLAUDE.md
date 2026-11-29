## Claude Code Overlay

Use Claude subagents for subjective scoring work. **Do not use `--runner codex`** — use Claude subagents exclusively.

### Review workflow

Run `amussis review --prepare` first to generate review data, then use Claude subagents:

1. **Prepare**: `amussis review --prepare` — writes `query.json` and a per-run blind packet, then prints `Blind packet: <path>`. Take the path from that line or from `query.json`'s top-level `blind_packet_path`; it is unique to each run, so never assume a fixed filename.
2. **Launch subagents**: Split the review across N parallel Claude subagents (one message, multiple Task calls). Each agent reviews a subset of dimensions.
3. **Merge & import**: Merge agent outputs, then `amussis review --import merged.json --manual-override --attest "Claude subagents ran blind reviews against <blind-packet-path>" --scan-after-import`, replacing `<blind-packet-path>` with the path `--prepare` printed after `Blind packet:` — the attestation must name the packet the subagents actually read.

#### How to split dimensions across subagents

- Read `dimension_prompts` from `query.json` for dimensions with definitions and seed files.
- Read this run's blind packet — the path printed after `Blind packet:` by `--prepare`, also stored as `query.json`'s top-level `blind_packet_path` — for the review data (no score targets, no anchoring data).
- Group dimensions into 3-4 batches by theme (e.g., architecture, code quality, testing, conventions).
- Launch one Task agent per batch with `subagent_type: "general-purpose"`. Each agent gets:
  - The codebase path and list of dimensions to score
  - The blind packet path to read
  - Instruction to score from code evidence only, not from targets
- Each agent writes output to `results/batch-N.raw.txt` (matching the batch index). Merge assessments (average overlapping dimension scores) and concatenate findings.

### Subagent rules

1. Each agent must be context-isolated — do not pass conversation history or score targets.
2. Agents must consume this run's blind packet (not full `query.json`) to avoid score anchoring — resolve it from the `Blind packet:` line or `query.json`'s `blind_packet_path`, never from a hardcoded filename.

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
