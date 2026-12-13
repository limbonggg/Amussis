# W3 packet — SATD detector (TODO/FIXME/HACK/XXX)

Worktree /home/viclatez/w-w3, branch feat/3-autonomous. ABSOLUTE paths. Report to local/reports/w3-completion.md. NO PUSH.

## Why

Research Q3: SATD (self-admitted technical debt) correlates with urgency (OR 1.95, EmpiricalSE 2025); Amussis has no TODO/FIXME detector.

## Design (architect-fixed)

1. **`amussis/engine/detectors/satd.py`** (new, L1 pure algorithm — ZERO language imports): `detect_satd(path: Path, file_finder, *, markers=("TODO","FIXME","HACK","XXX"), max_files=None) -> tuple[list[dict], int]`. Use the same file-finder/scope pattern as flat_dirs (read `_framework/base/shared_phases_structural.py:193` call site + flat_dirs detect signature). Read bytes line-by-line; match a marker as a WORD inside a comment context: line contains a comment introducer (`#`, `//`, `/*`, `*`, `--`, `<!--`, `;`) OR the line starts with the marker. Case-sensitive uppercase markers only (avoid false positives on words like "todos"). Emit ONE finding per file: `{"file": relpath, "markers": {"TODO": n, ...}, "count": total, "line": first_marker_line}`. Skip binary files (null byte in first chunk) and huge files (bounded read).
2. **Wire into shared structural phases** (`amussis/languages/_framework/base/shared_phases_structural.py`) so every plugin gets it. Follow flat_dirs wiring exactly (issue ids, counts dict shape).
3. **Catalog entry** in `amussis/base/registry/catalog_entries.py`: id `satd`, dimension "Code quality", action `fix` (or the closest existing action vocabulary — inspect), tier 4, auto_queue=True, no fixers, no subjective_dimensions (keep mechanical-only; do NOT mark_dims_stale).
4. **Scoring**: verify the new findings flow into the Code quality dimension through the existing pipeline (no weight table exists per detector — confirm via a scoring test: fixture with TODO comments → finding appears + dimension weighted failures include it). If a scoring registration step exists for new detectors (grep on_detector_registered consumers), wire it.

## Caution

- Adding a detector changes scores wherever TODO markers exist — EXPECTED behavior, not a bug. Broad sweep will show score-pin changes on fixtures containing markers; triage each: if the fixture legitimately contains a TODO marker, update the pin with a comment naming the new detector; if not, investigate. NEVER weaken score honesty.
- Do not scan the repo root in tests. Fixtures under tmp_path only.

## Acceptance

- Detector unit tests: markers counted per file, comment-context gating (bare "TODO" in a string literal on a non-comment line? decide + pin the behavior), binary skip, scope respect, deterministic order.
- Integration: scan a tmp fixture with TODO/FIXME → finding id `satd::<rel>::...` present, counts correct.
- Gates: lint, typecheck, arch (detector must not import languages), filesize, detectors/scoring/scan suites, broad sweep (PIL exempt). Report with triage of every changed pin.
