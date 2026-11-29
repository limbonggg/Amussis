## Cursor Overlay

Cursor supports native subagents via `.cursor/agents/` definitions. Use them
for context-isolated subjective reviews.

### Review workflow

Define a reviewer agent in `.cursor/agents/amussis-reviewer.md`:

```markdown
---
name: amussis-reviewer
description: Scores subjective codebase quality dimensions for amussis
tools:
  - read
  - search
---
```

Generate the batch prompts and run directory first:

```bash
amussis review --run-batches --dry-run
```

It writes `prompts/batch-N.md`, creates `results/`, and prints the run directory
and `Blind packet:` path.

Launch one reviewer subagent per prompt file in small waves. Each agent reads its
prompt and the run's blind packet and writes its JSON result to
`results/batch-N.raw.txt` (matching the batch index).

Import with `amussis review --import-run .amussis/subagents/runs/<run-id> --scan-after-import`
— durable trusted-internal scores. A hand-merged `--import` is issues-only;
`--manual-override` scores are provisional and reset on the next scan.

<!-- amussis-overlay: cursor -->
<!-- amussis-end -->
