# Publishing to PyPI

The public release is gated on the D-18 evidence: one honest external cycle
with zero force flags and a strict score reflecting only verified work. The
mechanics below are prepared in-repo; publishing itself is owner-triggered by
pushing a version tag.

## Release criteria

- `main` is green on every required CI job, including `package-smoke`.
- `CHANGELOG.md` has the release section finalized and no unreleased entries
  that belong to the release.
- `pyproject.toml` version is `X.Y.Z` and the annotated tag is `vX.Y.Z`;
  the publish workflow fails closed unless the tag equals `v` + the
  `pyproject.toml` version.
- The external honest-cycle evidence is recorded under `local/reports/` (or
  linked from the release PR) with zero force flags and a strict score that
  reflects only verified work.
- Release notes are drafted from `dev/release/RELEASE_NOTES_TEMPLATE.md`.
- The owner has approved the release timing.

## Trusted publishing setup (one-time)

1. On PyPI, add a pending trusted publisher for project `amussis`:
   - owner: `limbonggg`
   - repository: `Amussis`
   - workflow: `pypi-publish.yml`
   - environment: `pypi`
2. In the GitHub repository, create the `pypi` environment (no secrets are
   required; the workflow requests `id-token: write`).
3. Do not add a PyPI API token to the repository; publishing uses OIDC.

## Tag and publish

1. Bump `version` in `pyproject.toml` and finalize `CHANGELOG.md`.
2. Commit the release preparation on `main` and wait for required CI.
3. Create and push an annotated tag:

   ```bash
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin vX.Y.Z
   ```

4. `.github/workflows/pypi-publish.yml` verifies the tag/version match,
   runs `make package-smoke`, builds the sdist and wheel with
   `--no-isolation` from the pinned `setuptools`/`wheel` in
   `requirements/ci.txt`, runs `twine check`, and publishes with
   `pypa/gh-action-pypi-publish` via OIDC.
5. Verify from a clean environment:

   ```bash
   python -m venv /tmp/amussis-release-check
   . /tmp/amussis-release-check/bin/activate
   python -m pip install "amussis==X.Y.Z"
   amussis --version
   ```

6. Confirm the PyPI project page shows the expected version and files.

## Rollback

- Yank the release on PyPI (do not delete it) and publish a patch release
  with the fix.
- Keep the tag and release notes; never force-push a published tag.
- If the failure is in the workflow only, fix the workflow and publish the
  next patch tag rather than reusing the yanked version.
