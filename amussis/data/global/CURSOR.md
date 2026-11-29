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

Use the prompt from the "Reviewer agent prompt" section above.

Launch multiple reviewer subagents, each with a subset of dimensions.
Each agent writes its output to `results/batch-N.raw.txt` (matching the batch index).
Merge assessments (average where dimensions overlap) and findings, then import.

<!-- amussis-overlay: cursor -->
<!-- amussis-end -->
