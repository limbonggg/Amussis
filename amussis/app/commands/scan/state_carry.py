"""Carry a scan's in-memory state changes onto the freshly reloaded document.

The scan builds state changes in memory, then merges them onto the document
reloaded under the state lock. Carrying whole top-level values would overwrite
a concurrent writer's update to a different sub-entry of the same mapping (a
lost update), so mapping values merge per sub-entry: baseline -> runtime ->
fresh.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from amussis.state_io import StateModel

if TYPE_CHECKING:
    from amussis.app.commands.scan.workflow_reporting import ScanRuntime

_ISSUE_STATE_KEYS = frozenset({"work_items", "issues"})


def _apply_runtime_entries(merged: dict, base: dict, runtime_value: dict) -> None:
    for sub_key, sub_value in runtime_value.items():
        if sub_key not in base or base[sub_key] != sub_value:
            merged[sub_key] = sub_value
    for sub_key in base:
        if sub_key not in runtime_value:
            merged.pop(sub_key, None)


def _merge_carried_value(baseline: Any, runtime_value: Any, fresh_value: Any) -> Any:
    """Merge one carried top-level value into the freshly reloaded one.

    Mappings merge per sub-entry, three-way between ``baseline`` (the document
    as the scan loaded it), ``runtime_value`` (what the scan changed it to),
    and ``fresh_value`` (the document as reloaded under the lock):

    * a sub-entry the scan removed (in baseline, gone from runtime) is deleted;
    * a sub-entry the scan changed (absent from baseline, or different) wins;
    * an untouched sub-entry keeps ``fresh_value``, so a concurrent writer's
      update to it survives.

    Non-mappings have no sub-entries to preserve: the scan's whole value wins.
    """
    if not isinstance(runtime_value, dict):
        return runtime_value
    base = baseline if isinstance(baseline, dict) else {}
    merged = dict(fresh_value) if isinstance(fresh_value, dict) else {}
    _apply_runtime_entries(merged, base, runtime_value)
    return merged


def _carry_scan_accumulated_state(
    runtime: ScanRuntime,
    fresh: StateModel,
) -> None:
    """Re-apply this invocation's in-memory changes onto the on-disk document.

    The merge reloads state under the lock so a concurrent writer's update is not
    lost. That reload would also drop what this scan built up in memory before the
    merge, so every non-issue key that differs from ``state_baseline`` (the
    document as loaded, before the scan touched it) is carried forward. Issue maps
    are excluded: ``merge_scan`` merges into the on-disk copy on purpose.
    ``plan`` is excluded too: post-scan plan reconciliation owns it and
    rewrites it against the reloaded document.

    A carried value is not copied whole: mapping values merge per sub-entry
    (see :func:`_merge_carried_value`) so a concurrent writer's update to a
    sub-entry this scan did not touch is preserved, while sub-entries the scan
    changed or removed still win.
    """
    baseline = runtime.state_baseline
    for key, value in runtime.state.items():
        # Issue maps merge via merge_scan; plan is owned by post-scan plan
        # reconciliation against the reloaded document.
        if key in _ISSUE_STATE_KEYS or key == "plan":
            continue
        if key in baseline and baseline[key] == value:
            continue
        fresh[key] = _merge_carried_value(baseline.get(key), value, fresh.get(key))
