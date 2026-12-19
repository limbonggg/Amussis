## Summary

<!-- What changes for a user of Amussis, and why? Link the issue or RFC when one exists. -->

## Type of change

- [ ] Bug fix
- [ ] New feature or detector
- [ ] Scoring, review, or state-contract change
- [ ] Documentation or developer experience
- [ ] CI, packaging, or release tooling
- [ ] Refactor with no intended behavior change

## What changed

<!-- Describe the implementation and any user-visible output, flags, schema, or compatibility impact. -->

## Verification

List the commands you ran and their results. Name any gate you could not run and why.

- [ ] `make ci-fast`
- [ ] `make ci` (includes `package-smoke`)
- [ ] `make scan-blobs` (required if the diff adds a non-text file)
- [ ] Additional targeted tests:

```text
(paste results here)
```

## Checklist

- [ ] A regression test covers the change, or this PR explains why no test applies.
- [ ] `CHANGELOG.md` has an `[Unreleased]` entry for user-visible changes.
- [ ] Documentation was edited under `docs/` (and `make sync-docs` was run if `docs/SKILL.md` or `docs/scoring.md` changed).
- [ ] Public behavior, exit codes, JSON envelopes, state schema, or stability guarantees were updated in `docs/reference/` where affected.
- [ ] No binary, archive, or encoded payload was added without a `.github/blob-allowlist.txt` entry.
- [ ] Commit subjects describe the change, not the development process.
- [ ] I reviewed the final diff for secrets, private paths, and unintended generated files.
