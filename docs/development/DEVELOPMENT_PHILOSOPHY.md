# Development Philosophy

This is a tool for agents. That shapes everything about how we build it.

## Agent-first

The primary user is an AI coding agent, not a human. The CLI output, the scoring model, the state format — all of it is optimized for agent consumption. Humans interact with it, but when there's a tradeoff between agent effectiveness and human UX, agent wins.

## No compatibility promise

Agents don't care about API stability the way human integrations do. We change things when we find a better way to do them. If you need a fixed contract, pin a version or fork. The repository's standing rule is no compatibility promise; [`docs/reference/stability.md`](../reference/stability.md) describes the current preview surface for users, not a commitment that internal or pre-1.0 contracts cannot change.

Implementation policy in this repo:

- Data compatibility shims are allowed at input boundaries (for example: accepting old payload keys while normalizing to one internal shape).
- Functionality compatibility shims are disallowed by default, with one narrow exception: temporary passthrough-only compatibility facades that forward to canonical modules without adding behavior.
- If behavior changes, update call sites directly in-repo instead of adding behavioral shims.
- Any temporary compatibility shim must include an owner + removal issue/date, and should be removed quickly after callers migrate.

## The score is the point

The whole thing exists to give agents a north-star they can optimize toward. We collect objective signals, ask subjective questions, and combine them into one score. That score is an external objective — agents are already trained to optimize toward goals, and we're giving them a goal that happens to mean "make this codebase genuinely good."

## The score has to be honest

This is the thing we care about most. If an agent can game the score to 100 without actually improving anything, the tool is worthless. So we put a lot of effort into making sure score improvement tracks real quality improvement:

- Attestation requirements on resolution — agents have to describe what they actually did
- Wontfix still counts against strict score — you can't dismiss your way to a perfect number
- Subjective assessments are cross-checked — if scores land suspiciously close to targets, they get flagged or reset
- Subjective findings carry a **75% budget** of the overall score because that's where real quality lives; the split is a budget, not a fixed share. With no subjective assessment the score is 100% mechanical, and partial assessment scales the subjective share by the assessed weight (see `docs/scoring.md`).

## Language-agnostic

The scoring model and the core engine don't know about any specific language. Language-specific stuff lives in plugins. The principles and scoring intent stay the same whether you're scanning TypeScript, Python, or Rust. Currently 31 languages, and the plugin framework makes adding more straightforward.

## Architectural boundaries

We keep a few rules concrete so the codebase stays workable as it grows:

- Command entry files are thin orchestrators — behavior lives in focused modules underneath them
- Prefer plain imports; dynamic imports are for genuinely dynamic targets such as plugin discovery and optional dependencies, not ordinary cycle avoidance
- Persisted schemas are owned by `engine/_state/` and `engine/_plan/schema/`; root `state*.py` modules are compatibility facades, and command modules don't invent ad-hoc persisted fields
- Major boundaries have regression tests so refactors don't silently break things

## Lifecycle phases

The default scan is **mechanical-first**: `--profile objective` (the default) does
not synthesize subjective placeholders, so objective work is executable
immediately. `--profile full` additionally synthesizes subjective-review
placeholders; a review can also be requested explicitly with `review --prepare`.
The queue lifecycle is documented in [`QUEUE_LIFECYCLE.md`](QUEUE_LIFECYCLE.md).

1. **Initial reviews** — When a full-profile scan synthesizes review
   placeholders, or an operator requests review directly, those review items are
   available before objective work; they are optional rather than a mandatory
   gate on a default mechanical scan.
2. **Communicate score** — `workflow::communicate-score` is normally handled as
   score bookkeeping by sync: `sync_communicate_score_needed` rebaselines
   `plan_start_scores` and auto-resolves the workflow id instead of appending it
   to `queue_order`. The synthetic work item is built only when the id is already
   queued.
3. **Create plan** — `workflow::create-plan` is queued when reviews are complete
   and objective backlog exists.
4. **Triage** — the seven triage stages (`triage::strategize` → `observe` →
   `reflect` → `organize` → `enrich` → `sense-check` → `commit`) are optional
   tools. A review-issue snapshot change injects them when the batch is large or
   policy approves it; small post-completion batches are deferred and escalate
   after three scans or seven days.
5. **Objective work** — Mechanical issues ranked by dimension impact.

Key constraint: full reconcile runs during `scan`. Review import is a narrower
lifecycle entrypoint: it can add review issues, queue workflow follow-up, and
refresh the scorecard badge for trusted score imports. A boundary-ready import
that carries a review delta, score change, or trusted coverage can still call
`reconcile_plan` (including auto-clustering), so the reconcile path is
conditional rather than absent.

### Lifecycle integration tests

`amussis/tests/commands/test_lifecycle_transitions.py` exercises each transition programmatically — completing items via `purge_ids` between reconcile calls, matching the real CLI flow where reconcile only runs at scan boundaries.
