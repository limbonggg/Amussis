## Summary

<!-- What changes for a user of Amussis, and why. -->

## Gates run

<!-- Tick what you ran; name anything you could not run. -->

- [ ] `make ci-fast`
- [ ] `make ci` (includes `package-smoke`)
- [ ] `make scan-blobs` (required if the diff adds a non-text file)

## Checklist

- [ ] A regression test covers the change (or the PR explains why none applies)
- [ ] `CHANGELOG.md` has an `[Unreleased]` entry for user-visible changes
- [ ] Documentation edited in `docs/` (not the bundled `amussis/data/global/` copies)
- [ ] No binary, archive, or encoded payload added without a `.github/blob-allowlist.txt` entry
- [ ] Commit subjects describe the change, not internal process (the `commit-msg` hook enforces this)
