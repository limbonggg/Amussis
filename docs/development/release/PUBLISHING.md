# Releasing Amussis

Amussis is distributed from this repository: there is no package-index
release. A release is an annotated Git tag plus a GitHub Release that carries
the release notes.

Tags are not used yet for the current pre-release line; no release tag has
been created or pushed. The public release is gated on one full honest external cycle with zero force
flags and a strict score reflecting only verified work.
`docs/development/release/EXTERNAL-CYCLE-EVIDENCE.md` records the full
`foutaise/texttable` cycle (queue drained, zero force flags, strict 98.2 ==
verified 98.2), so the external-cycle gate is met. The mechanics below are prepared in-repo;
releasing itself is owner-triggered by pushing a version tag and still
requires the remaining release criteria.

## Release criteria

- `main` is green on every required CI job, including `package-smoke`.
- `CHANGELOG.md` has the release section finalized and no unreleased entries
  that belong to the release.
- `pyproject.toml` version is `X.Y.Z` and the annotated tag is `vX.Y.Z`.
- A full external honest-cycle evidence entry is recorded in
  `docs/development/release/EXTERNAL-CYCLE-EVIDENCE.md` (or a tracked release note linked here)
  with zero force flags and a strict score that reflects only verified work.
  The `texttable` entry satisfies this criterion; the earlier `requests` entry
  is kept as partial mechanics evidence only.
- Release notes are drafted from `docs/development/release/RELEASE_NOTES_TEMPLATE.md`.
- The owner has approved the release timing; no tag has been pushed yet.

## Tag and release

1. Bump `version` in `pyproject.toml` and finalize `CHANGELOG.md`.
2. Commit the release preparation on `main` and wait for required CI.
3. Create and push an annotated tag:

   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

4. Draft a GitHub Release from the tag, using the notes from
   `docs/development/release/RELEASE_NOTES_TEMPLATE.md`. The release carries
   notes only; no package artifact is published.
5. Verify from a clean environment by installing the tag:

   ```bash
   uv tool install --no-config --python 3.11 \
     "amussis[full] @ git+https://github.com/limbonggg/Amussis.git@vX.Y.Z"
   amussis --version
   ```

## Rollback

- Keep the tag and the release notes; never force-push or move a published
  tag.
- Edit the GitHub Release to mark it withdrawn and publish a patch release
  with the fix.
