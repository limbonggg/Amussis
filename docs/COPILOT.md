## GitHub Copilot Overlay

### Copilot CLI

Install a personal skill shared across projects with `amussis setup --interface copilot`.
This writes `~/.copilot/skills/amussis/SKILL.md` in the home directory of the
environment running Amussis, including Linux/WSL. Run `/skills reload` in an
existing Copilot CLI session after installation.

For a project-local installation, run `amussis update-skill copilot` from the
project root (or set `AMUSSIS_ROOT` explicitly). This updates
`.github/copilot-instructions.md`, which Copilot CLI also reads.

Use context-isolated subagents for subjective review when available. Otherwise,
follow the manual review workflow in the base skill. The agent definitions below
are specific to VS Code.

### VS Code

VS Code Copilot supports native subagents via `.github/agents/` definitions.
Use them for context-isolated subjective reviews.

### Review workflow

Define a reviewer in `.github/agents/amussis-reviewer.md`:

```yaml
---
name: amussis-reviewer
tools: ['read', 'search']
---
```

Generate the batch prompts with `amussis review --run-batches --dry-run`; it
writes `prompts/batch-N.md`, creates `results/`, and prints the run directory
and `Blind packet:` path.

Define an orchestrator in `.github/agents/amussis-review-orchestrator.md`:

```yaml
---
name: amussis-review-orchestrator
tools: ['agent', 'read', 'search']
agents: ['amussis-reviewer']
---
```

Assign one or more `prompts/batch-N.md` files to each `amussis-reviewer` call
(Copilot runs them concurrently). Each call reads its prompt and the run's blind
packet and writes its JSON result to `results/batch-N.raw.txt`.

Import with `amussis review --import-run .amussis/subagents/runs/<run-id> --scan-after-import`
— durable trusted-internal scores. A hand-merged `--import` is issues-only;
`--manual-override` scores are provisional and reset on the next scan.

<!-- amussis-overlay: copilot -->
<!-- amussis-end -->
