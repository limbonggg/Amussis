# Changelog

All notable changes to Amussis are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Sub-path scans disclose how many external test files were considered for
  static coverage mapping, persist the count in scan coverage state and
  `query.json`, and document that the scan never executes tests.

### Changed

- Zone overrides are scoped to the project root that recorded them, so setting
  or clearing a path in one repository no longer changes another repository's
  zone or score. Legacy flat entries remain global until explicitly adopted or
  removed per file, and `config unset zone_overrides` now refuses a cross-project
  wipe.

### Fixed

- Python scans no longer treat an unavailable unused-import linter or a refused
  supplemental ruff smell run as a clean detector. Refusals publish reduced
  coverage with remediation, omit an unmeasured denominator, and cannot
  auto-resolve or verify findings by absence.


## [0.1.1] - 2026-11-27

### Changed

- Reset Amussis to an independent 0.1.1 release line and adopted the MIT
  license.
- Removed inherited release history and upstream attribution; authorship is
  recorded as Amussis contributors.
