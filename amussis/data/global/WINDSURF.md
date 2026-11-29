## Windsurf Overlay

Windsurf does not support spawning subagents from within a Cascade session.
If not using the batch runner, parallel reviews require the user to open
multiple Cascade panes manually.

### Review workflow

1. Run `amussis review --run-batches --dry-run` to generate one prompt per
   investigation batch, the blind packet, and `results/` under
   `.amussis/subagents/runs/<run-id>/`; it prints the run directory.
2. Ask the user to open additional Cascade panes for parallel review. Assign
   each pane one or more `prompts/batch-N.md` files; the tool decides the batch
   layout, so do not regroup dimensions yourself.
3. Each pane reads its prompt and the run's blind packet, scores only its
   assigned batches, and writes each JSON result to `results/batch-N.raw.txt`
   (matching the batch index).
4. In the primary pane, import with
   `amussis review --import-run .amussis/subagents/runs/<run-id> --scan-after-import`
   — durable trusted-internal scores. A hand-merged `--import` is issues-only;
   `--manual-override` scores are provisional and reset on the next scan.

If the user prefers a single-pane workflow, run the prompt files sequentially
in one session.

<!-- amussis-overlay: windsurf -->
<!-- amussis-end -->
