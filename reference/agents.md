# Agent interfaces

Amussis ships one operating skill and a small overlay per agent interface. The
skill is the full workflow guide; install it once and let the agent follow it.
This page is the install matrix, not a second copy of the workflow.

## The two install targets

| Command | Scope | What it writes |
| --- | --- | --- |
| `amussis update-skill <interface>` | Project-local | A skill document in the current directory (or `AMUSSIS_ROOT`), committed with the project if you choose |
| `amussis setup --interface <interface>` | Personal, shared across projects | A skill under the user's home directory |

`update-skill` installs into the project you run it from. `setup` detects the
assistant's configuration directory under `~` and installs the global skill
there; without `--interface` it tries every interface whose directory exists
and skips the rest.

## Interface matrix

| Interface | `update-skill` target (project-local) | `setup` global target |
| --- | --- | --- |
| `amp` | `.agents/skills/amussis/SKILL.md` | `~/.config/agents/skills/amussis/SKILL.md` |
| `claude` | `.claude/skills/amussis/SKILL.md` | `~/.claude/skills/amussis/SKILL.md` |
| `codex` | `.agents/skills/amussis/SKILL.md` | `~/.codex/AGENTS.md` |
| `copilot` | `.github/copilot-instructions.md` | `~/.copilot/skills/amussis/SKILL.md` |
| `cursor` | `.cursor/rules/amussis.md` | not supported |
| `droid` | `.factory/skills/amussis/SKILL.md` | not supported |
| `gemini` | `AGENTS.md` | `~/.gemini/skills/amussis/SKILL.md` |
| `hermes` | `AGENTS.md` | not supported |
| `opencode` | `.opencode/skills/amussis/SKILL.md` | `~/.config/opencode/skills/amussis/SKILL.md` |
| `qwen` | `.qwen/skills/amussis/SKILL.md` | `~/.qwen/skills/amussis/SKILL.md` |
| `rovodev` | `.rovodev/skills/amussis/SKILL.md` | `~/.rovodev/skills/amussis/SKILL.md` |
| `windsurf` | `AGENTS.md` | not supported |

For shared instruction files such as `AGENTS.md`, `update-skill` replaces
only its own marked section; dedicated skill files are overwritten wholesale.
Amp and Codex share the latter kind of project target, so installing one
rewrites the file with that interface's overlay; choose the interface whose
overlay that project should use.

`update-skill` accepts an interface name or auto-detects an existing install
when the name is omitted. `setup` accepts only the eight interfaces with a
global target and requires that assistant's configuration directory to exist.

## Personal install example

```bash
amussis setup --interface copilot
```

This writes `~/.copilot/skills/amussis/SKILL.md`. Re-run `setup` after
upgrading Amussis to refresh a stale personal skill. In WSL, `~` is the Linux
user's home; a working directory under `/mnt/c` does not select a Windows
installation.

## The workflow itself

The installed document is the operating manual: the loop, triage gates,
attestation requirements, and review workflow. Read the source at
[docs/SKILL.md](../docs/SKILL.md), or run `amussis update-skill <interface>`
and let the agent read its installed copy.

## Related

- [CLI reference](cli.md) — `setup`, `update-skill`, and the rest of the surface.
- [Trust model](trust.md) — what a scanned repository may and may not decide.
