## Gemini CLI Overlay

Gemini CLI has experimental subagent support, but subagents currently run
sequentially (not in parallel). Review dimensions one at a time.

### Setup

Enable subagents in Gemini CLI settings:
```json
{
  "experimental": {
    "enableAgents": true
  }
}
```

Optionally define a reviewer agent in `.gemini/agents/amussis-reviewer.md`:

```yaml
---
name: amussis-reviewer
description: Scores subjective codebase quality dimensions for amussis
kind: local
tools:
  - read_file
  - search_code
temperature: 0.2
max_turns: 10
---
```

### Review workflow

1. Run `amussis review --run-batches --dry-run` to generate one prompt per
   investigation batch and `results/` under `.amussis/subagents/runs/<run-id>/`;
   it prints the run directory and `Blind packet:` path.
2. Invoke the reviewer agent once per `prompts/batch-N.md`, sequentially. Each
   invocation reads its prompt and the run's blind packet, and writes its JSON
   result to `results/batch-N.raw.txt`.
3. Import with `amussis review --import-run .amussis/subagents/runs/<run-id> --scan-after-import`
   — durable trusted-internal scores. A hand-merged `--import` is issues-only;
   `--manual-override` scores are provisional and reset on the next scan.

When Gemini CLI adds parallel subagent execution, run the prompt files
concurrently instead of sequentially.

<!-- amussis-overlay: gemini -->
<!-- amussis-end -->
