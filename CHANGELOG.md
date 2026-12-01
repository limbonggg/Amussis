# Changelog

All notable changes to Amussis are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

Initial public release: a codebase health scanner that scores mechanical and
subjective quality, then works through a persistent, prioritized fix queue.

### Added

- Go dependency analysis: file-level dependency graphs built from `go.mod`
  module paths and intra-module import resolution (all files of an imported
  package count as importers), powering the `deps`, `cycles`, and `orphaned`
  detect commands, review setup, and visualization. Stdlib, cgo, and external
  imports are skipped; `_test.go` and `package main` files are build roots.
- Scans for 31 languages, with full-depth plugins for TypeScript, Python, C#,
  C++, Dart, GDScript, Go, and Rust, and linter-backed support for the rest.
- Mechanical scoring across file health, code quality, duplication, test
  health, and security, with per-detector potential, failures, and dimension
  weights.
- LLM-based subjective review across 20 dimensions, including elegance,
  contracts, type safety, abstraction fit, and design coherence, with packet
  preparation, batch runners, and import of external assessments.
- A persistent living plan in `.amussis/`: review, plan creation, triage
  stages, an ordered execution queue, clusters, skips, and reopen.
- Strict, lenient, objective, and scan-verified score channels, plus
  attestation-gated suppressions, exclusions, zone changes, and operator
  settings.
- Scorecard image generation, JSON output for status and queue surfaces, and a
  CI profile for full-codebase health gates.
- A documented CLI contract: stable exit codes, payload-only stdout, and
  diagnostics on stderr.
- Human reference documentation for the CLI, trust model, CI usage, and agent
  interfaces, alongside the bundled agent skill.
