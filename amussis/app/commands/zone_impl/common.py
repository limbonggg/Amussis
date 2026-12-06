"""Zone override shared helpers: classification view, targets, notes."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.base import config as config_mod
from amussis.base.config import ConfigView
from amussis.base.config.zone_scope import ZoneOverrideView
from amussis.base.discovery.file_paths import rel_to_project, resolve_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.enums import Status
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.base.tooling import check_config_staleness
from amussis.state_io import work_items_of
from amussis.engine.contracts.zones import ZONE_POLICIES, Zone, normalize_zone


_VALID_ZONE_VALUES = frozenset(zone.value for zone in Zone)

_IGNORED_SCOPE_RANK: dict[str | None, int] = {
    "project": 0,
    "global": 1,
    "legacy": 2,
    None: 3,
}


def _zone_overrides(config: ConfigView) -> dict[str, str]:
    """Return the flat effective override mapping loaded into *config*.

    ``load_config`` projects the v2/legacy storage down to one flat
    ``{rel_path: zone}`` map before a command sees it, so classification and
    the scan share one view. A hand-built config (tests, embedding callers)
    can still carry ``null`` or a wrong type; any non-mapping reads as "no
    overrides" with a warning instead of a traceback. ``null`` is the
    documented "no overrides" spelling and stays quiet.

    The read is pure: nothing is written back to *config* or to disk.
    """
    raw = config.get("zone_overrides")
    if isinstance(raw, dict):
        return raw
    if raw is not None:
        print(
            colorize(
                "  Warning: ignoring malformed 'zone_overrides' in config "
                f"(expected an object, got {type(raw).__name__}); "
                "no overrides are active.",
                "yellow",
            )
        )
    return {}


def _operator_zone_view() -> ZoneOverrideView:
    """Return the raw operator view used only to label override sources.

    The flat map from ``load_config`` stays the classification input; this
    view answers the one question the flat map cannot: whether a path is a
    project entry, a global entry, or an entry belonging to another project.
    """
    return config_mod.operator_zone_override_view()


def _warn_malformed_zone_overrides(view: ZoneOverrideView) -> None:
    """Report the malformed envelope entries a read had to ignore."""
    if not view.malformed:
        return
    details = ", ".join(
        f"{location} ({reason})"
        for location, reason in sorted(view.malformed.items())[:3]
    )
    noun = "entry" if len(view.malformed) == 1 else "entries"
    print(
        colorize(
            f"  Warning: ignoring {len(view.malformed)} malformed zone override "
            f"{noun} in the operator config: {details}.",
            "yellow",
        )
    )


def _zone_target_candidates(filepath: str) -> list[tuple[Path, str]]:
    """Return ``(absolute path, project-relative key)`` candidates for a path.

    Two spellings can name the same file: relative to the shell's CWD (what
    the user typed) and relative to the project root (the tool's own path
    grammar, and the spelling every stored override key uses). Both are
    resolved, and only candidates that stay inside the project root are
    offered -- a path that escapes it can never match a discovery key, so
    persisting it would create an override nothing ever applies.
    """
    root = Path(get_project_root()).resolve()
    raw = Path(filepath)
    resolved_candidates = [Path(filepath).resolve()]
    if not raw.is_absolute():
        resolved_candidates.append(Path(resolve_path(filepath)))
    candidates: list[tuple[Path, str]] = []
    seen: set[str] = set()
    for candidate in resolved_candidates:
        if not candidate.is_relative_to(root):
            continue
        key = rel_to_project(candidate)
        if key in seen:
            continue
        seen.add(key)
        candidates.append((candidate, key))
    if not candidates:
        raise UsageError(
            f"Path is outside the project: {filepath} (project root: {root})"
        )
    return candidates


def _resolve_zone_target(filepath: str) -> tuple[Path, str]:
    """Return the file the user named and the key an override must use."""
    candidates = _zone_target_candidates(filepath)
    for candidate, key in candidates:
        if candidate.is_file():
            return candidate, key
    existing = next((c for c, _ in candidates if c.exists()), candidates[0][0])
    if existing.exists():
        raise UsageError(
            f"Zone overrides apply to a single file, not a directory: {filepath}"
        )
    raise UsageError(
        f"No such file in the project: {filepath} (resolved to {existing})"
    )


def _open_issue_count(state, key: str, resolved: Path) -> int:
    """Count the open issues a zone override touches (read-only)."""
    issues: Mapping[str, object] = work_items_of(state)
    targets = {key, str(resolved)}
    return sum(
        1
        for issue in issues.values()
        if isinstance(issue, dict)
        and issue.get("status") == Status.OPEN
        and str(issue.get("file", "")) in targets
    )


def _warn_scores_may_be_stale(config: ConfigView) -> None:
    """Tell the user the published score predates the change."""
    warning = check_config_staleness(config)
    if warning:
        print(colorize(f"  {warning}", "yellow"))


def _zone_effect_summary(zone_value: str) -> str:
    """Describe what zoning into *zone_value* does, from the policy table.

    The refusal has to name the effect the user is buying, and the effect is a
    property of the policy, not of the zone's name: the excluded zones take the
    file out of the denominator as well as out of the detectors, while
    ``script`` raises the published score by deleting findings and leaves the
    file in the denominator. Recomputing the sentence from ``ZONE_POLICIES`` is
    the only way the message cannot claim an exclusion the policy does not
    perform -- the "excludes from scoring" wording was false for ``script``.

    Every branch is derived, so a future policy shape (a zone that excludes
    without skipping, or skips a single detector) gets a true sentence rather
    than one written for today's table.
    """
    zone = normalize_zone(zone_value)
    policy = ZONE_POLICIES.get(zone) if zone is not None else None
    if policy is None:
        return "removes findings from a scoring channel"
    count = len(policy.skip_detectors)
    removal = (
        f"removes that file's findings from {count} detector"
        f"{'s' if count != 1 else ''}"
    )
    if count and policy.exclude_from_score:
        return f"{removal} and excludes the file from the score denominator"
    if count:
        return f"{removal} while the file stays in the score denominator"
    if policy.exclude_from_score:
        return "excludes the file from the score denominator"
    return "removes no findings from scoring"


def _is_valid_zone_value(value: object) -> bool:
    """True only for a string that names an exact ``Zone`` value."""
    return isinstance(value, str) and value in _VALID_ZONE_VALUES


def _zone_override_scope(view: ZoneOverrideView, key: object) -> str | None:
    """Where *key* is stored, if the raw view knows it."""
    if not isinstance(key, str):
        return None
    if key in view.project:
        return "project"
    if key in view.global_:
        return "global"
    if key in view.legacy:
        return "legacy"
    return None


def _ignored_zone_entries(
    view: ZoneOverrideView, effective: dict[Any, Any]
) -> list[tuple[object, object, str | None]]:
    """Return deduped stored/effective entries no scan can apply, with scope.

    The effective map already applies precedence, but it cannot show a global
    value hidden by a valid project entry, nor an invalid project value that
    hides a valid global. Scan the raw scopes as well as the effective map;
    one row per ``(key, value)`` keeps the most specific scope.
    """
    found: dict[tuple[object, str], tuple[object, object, str | None]] = {}

    def _add(key: object, value: object, scope: str | None) -> None:
        if isinstance(key, str) and _is_valid_zone_value(value):
            return
        marker = (key, repr(value))
        previous = found.get(marker)
        if previous is None or (
            _IGNORED_SCOPE_RANK[scope] < _IGNORED_SCOPE_RANK[previous[2]]
        ):
            found[marker] = (key, value, scope)

    for key, value in view.project.items():
        _add(key, value, "project")
    for key, value in view.global_.items():
        _add(key, value, "global")
    for key, value in view.legacy.items():
        _add(key, value, "legacy")
    for key, value in effective.items():
        _add(key, value, _zone_override_scope(view, key))
    return sorted(
        found.values(),
        key=lambda item: (str(item[0]), repr(item[1]), item[2] or ""),
    )


def _global_zone_value(view: ZoneOverrideView, key: str) -> str | None:
    """The stored global value for *key*, explicit before legacy."""
    return view.global_.get(key) or view.legacy.get(key)


def _invalid_global_sentence(key: str, value: str, filepath: str) -> str:
    """Describe a stored global entry that no scan will apply.

    Shared by set/clear so every hint says the same thing: the entry exists in
    the global scope, scans and ``zone show`` ignore it, and only
    ``zone clear --global`` removes it. Never call it an override that applies
    to projects, and never suggest ``zone adopt`` -- adopt refuses it.
    """
    return (
        f"A global entry for {key} is '{value}', which is not a valid zone; "
        "scans and `zone show` ignore it. Remove it with "
        f"`amussis zone clear --global {filepath}`."
    )


def _other_project_override_note(count: int) -> str:
    """One sentence about other projects that keep their own override."""
    if count == 0:
        return "No other project has its own override for this path."
    if count == 1:
        return "1 other project keeps its own override for this path."
    return f"{count} other projects keep their own override for this path."
