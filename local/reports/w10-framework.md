# A8 — framework upward reach (w10-framework)

## Census

Runtime graph (`arch_graph --scope runtime`) before: 6 upward violations.
In-scope L2 `languages/_framework` → L4/L5: exactly **1** —
`generic_support/registration.py -> engine._scoring.policy.core`.
All other `_framework` → `engine.*` imports target L1 (`engine.contracts`,
`engine.detectors`), which is downward and legal. The other 5 upward edges
are out of scope (L1→L5, L4→L5, L1→L4 hook seam, L2→L3 facade module).

Measured after: 5 upward violations; L2→L4 row gone (L2 now reaches only
L0/L1/L3-facade/root).

## Classification & inversion

The sole edge was genuine policy knowledge held in the wrong layer:
`_register_generic_tool_specs` called `register_scoring_policy(...)`
directly. Inverted following the documented seam
(`base.registry.reset_hooks` exists so L2 never imports L4; policy.core
already cascaded unregistration via `on_detector_unregistered`):

- `DetectorMeta` (L0) gains `file_based`/`use_loc_weight`; generic-tool
  registration publishes `tier=tool["tier"], file_based=True` on the meta
  and no longer imports `engine._scoring.policy.core`.
- `policy/core.py` (L4) subscribes `on_detector_registered` with a sync
  that derives/updates/drops policies from the live registry
  (`_policy_from_meta` mirrors the builtin builder, incl.
  `is_scoring_excluded_detector` and zone overrides). Explicit
  `register_scoring_policy` entries are tracked and preserved.
- Bootstrap: `amussis/cli.py` imports the `state_scoring` facade, which
  guarantees the callback is subscribed before dispatch (a direct private
  import was rejected by the facade ratchet; the facade door is legal).
- Reset-base hardening: the builtin policy builder now sources the static
  catalog only, and an import-time sync backfills policies for detectors
  registered before policy.core loaded. This closes the cold-interpreter
  phantom window (reset between load and reload resurrecting runtime
  detectors from a polluted snapshot).

## Budget & docs

- `MAX_RUNTIME_UPWARD_EDGES` 27 → **26**; `policy.core` row removed from
  `RUNTIME_UPWARD_BY_TARGET` and both pin assertions.
- `dev/ARCHITECTURE.md`: cap mentions 27→26, measured count corrected to
  the live graph (5), §3 target row removed, L2 decision row rewritten
  (L4: no edges), stale "`_scoring/policy` imported by plugin
  registration" note replaced, facade §4 scoring count 46→43.
- `AGENTS.md`: both 27→26 mentions.
- Facade baseline re-baselined by deletion only: scoring 46→43 (the 3
  registration→policy.core pairs gone).

## Tests

- Updated `test_generic_registration_helpers` (dropped the deleted
  `register_scoring_policy` monkeypatch; now asserts tier/file_based ride
  on the meta and the name is absent from the module).
- New `test_register_detector_derives_scoring_policy_from_meta`
  (callback derivation incl. unregister cascade) and
  `test_cold_generic_registration_materializes_policy` (fresh interpreter:
  register before policy.core loads → cli bootstrap backfills → reset drops
  the probe, both tables back to 49, no phantoms; sandboxed env).

## Verification

- `make lint`: pass. `make typecheck` (mypy, 609 files): pass.
  `make arch` (3 contracts): pass. `make ci-contracts`: pass.
- Targeted: `test_generic_plugin`, split-direct registration,
  `test_lang_discovery` (74→49→74), arch boundaries incl. facade ratchet:
  pass.
- Broad sweep: 13478 passed, 20 skipped, 1 failed —
  `test_long_project_and_dimension_labels_wrap_and_stay_inside_the_card`
  (PIL rendering). Reproduced identically on the unmodified tree
  (stash-verified): pre-existing, unrelated.

## Residual risk

- Callback ordering: any future L4 subscriber must not assume policy.core
  is loaded unless reached via cli/facade or an explicit import; the
  import-time backfill covers late loads.
- The `_EXPLICIT_POLICY_DETECTORS` set grows only via the public
  `register_scoring_policy` door; direct dict writes would bypass it
  (none found in-tree).
