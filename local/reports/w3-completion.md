# W3 completion — SATD detector

Branch feat/3-autonomous, merged as 061897f.

`amussis/engine/detectors/satd.py`: counts TODO/FIXME/HACK/XXX markers in
comment contexts per file (word-boundary, comment-only, bounded file scan),
wired into the shared structural phase and the Python runtime phase, scored
through the Code quality dimension (catalog entry + detector registry).
Live fixture: two files with TODO/FIXME/HACK -> 2 open work items with
per-marker counts. The filesize ratchet caught a baseline bump attempt and
the catalog was split into `catalog_entries_more.py` instead; the ratchet
baseline was tightened 518 -> 508 in the same change.

## Gates
SATD unit + integration suites 18 + 80 passed; scoring suite; arch 60;
broad sweep clean except the known PIL/font environmental failure.
