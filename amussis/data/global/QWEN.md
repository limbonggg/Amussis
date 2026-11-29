## Qwen Code Overlay

Qwen Code loads skills from `.qwen/skills/<name>/SKILL.md` in a project or `~/.qwen/skills/<name>/SKILL.md` globally.

Install the project skill with:

```bash
amussis update-skill qwen
```

Install the global skill with:

```bash
amussis setup --interface qwen
```

Use the standard review workflow from the base skill. Automated `--runner qwen` batch reviews are not implemented yet; use the `--run-batches --dry-run` → `--import-run` workflow or another supported batch runner.

<!-- amussis-overlay: qwen -->
<!-- amussis-end -->
