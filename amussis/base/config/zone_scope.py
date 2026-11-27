"""Pure project scoping for the operator ``zone_overrides`` setting.

``zone_overrides`` lives in the operator config, but its keys are paths
relative to a project root.  A flat ``{rel_path: zone}`` map therefore has no
meaning without a root: the same relative path in an unrelated checkout gets
accepted as if it were the same file, so a zone set in project A silently
changes project B, and clearing it in B deletes A's decision.

Storage is a version-2 envelope under the same operator-config key::

    {
      "version": 2,
      "projects": {"<canonical project root>": {"<rel_path>": "<zone>"}},
      "global": {"<rel_path>": "<zone>"},
    }

Rules this module owns, so no consumer has to re-derive them:

* **Effective view** -- explicit/legacy global entries first, then the current
  project's bucket.  A project entry shadows the global entry for the same
  relative path; removing it reveals the global one again.
* **Legacy stays global** -- a flat ``{rel_path: zone}`` document (the
  pre-versioned shape) still applies to every project and is returned in
  :attr:`ZoneOverrideView.legacy`.  Reads are pure: parsing a legacy document
  never rewrites it.  Only an explicit operator write normalises it, and that
  normalisation preserves the effective view.
* **Identity** -- :func:`canonical_project_key` is the only project identity:
  the resolved root, case-normalised for the platform.  Symlink and ``..``
  spellings of the same root select the same bucket.
* **Malformed data is visible, never authoritative** -- ``None``, non-object
  roots, unknown versions, malformed buckets and non-string values never
  raise and never authorise a nested object as a zone.  The parsable entries
  still apply; every rejected piece is reported in
  :attr:`ZoneOverrideView.malformed` so the caller can warn instead of
  failing a scan.  Unknown versions quarantine the whole envelope: a schema
  this build does not understand must not change a score by guesswork.
* **Strict writes** -- the mutators refuse a document they cannot normalise
  (:class:`ZoneOverrideFormatError`) instead of silently discarding operator
  data.  They never mutate their argument and never touch the filesystem;
  persistence and locking stay with the operator-config door.

No engine imports: zone *names* are opaque strings here.  Validation of what
a zone means belongs to the engine's zone policy, not to the storage seam.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Envelope version this build writes and understands.
_VERSION = 2

_ENVELOPE_KEYS = frozenset({"version", "projects", "global"})

_MISSING = object()


@dataclass(frozen=True)
class ZoneOverrideView:
    """The parsed, project-aware view of one ``zone_overrides`` document.

    ``effective`` is the only map scan/review should consume: legacy entries,
    then the explicit version-2 global bucket, then the current project's
    bucket.  ``project``, ``global_`` and ``legacy`` keep the storage scopes
    disjoint so a caller can label and count where an entry came from:
    ``global_`` is the explicit ``global`` bucket and ``legacy`` is the flat
    pre-versioned map whose entries also apply to every project.
    ``other_projects`` maps each *other* canonical project root to its
    non-empty bucket: counts here are disclosed, never applied to this
    project.  ``malformed`` maps a location inside the document to the reason
    it was ignored; ``{}`` means a clean read.

    The instance is frozen, but the dictionaries it carries are ordinary
    dicts: they are fresh copies, so a caller may use them freely without
    affecting the source document or another call's result.
    """

    effective: dict[str, str]
    project: dict[str, str]
    global_: dict[str, str]
    legacy: dict[str, str]
    other_projects: dict[str, dict[str, str]]
    malformed: dict[str, str]


@dataclass(frozen=True)
class ZoneOverrideRemoval:
    """Result of :func:`remove_zone_override`.

    ``document`` is the new value to store.  ``removed_project`` and
    ``removed_global`` are the zone values that were removed from each scope
    (``None`` for the scope the call did not target).  ``remaining_global`` is
    the global zone still in force for the key afterwards -- what a removed
    project entry was shadowing, or the surviving global entry after a
    ``--global`` removal -- and ``None`` when no global entry exists.
    """

    document: dict[str, Any]
    removed_project: str | None
    removed_global: str | None
    remaining_global: str | None


class ZoneOverrideFormatError(ValueError):
    """The document cannot be safely read as a known shape by a strict write.

    Raised by the mutators for non-object roots, unknown versions, unknown
    envelope keys and malformed project/global buckets.  Refusing preserves
    the operator's data: normalising it would silently drop what this build
    does not understand.
    """


class ZoneOverrideNotFoundError(ValueError):
    """The targeted scope has no entry for the requested relative path."""


class ZoneOverrideConflictError(ValueError):
    """The current project already defines the entry being adopted."""


def canonical_project_key(project_root: Path | str | None = None) -> str:
    """Return the canonical identity of the active project root.

    ``get_project_root`` already resolves the path; resolving again is
    deliberate and keeps this function total for any caller that supplies an
    unresolved root.  ``os.path.normcase`` folds case where the platform's
    filesystem does (Windows), so two spellings of one checkout cannot split
    into two buckets.  This is the *only* identity function: no git remote, no
    repository-authored id and no CWD-relative spelling participates.
    """
    from amussis.base.discovery.paths import get_project_root

    root = get_project_root(project_root=project_root)
    return os.path.normcase(str(Path(root).resolve()))


def _canonical_stored_project_key(value: str) -> str:
    """Canonicalise a bucket key read from the document.

    Stored keys are written by :func:`canonical_project_key`, but a hand edit
    can leave an unresolved spelling (``..``, a symlink, different case).  A
    relative key cannot name a checkout canonically, so it is kept verbatim and
    simply never matches the current root.
    """
    path = Path(value)
    if not path.is_absolute():
        return value
    try:
        return os.path.normcase(str(path.resolve()))
    except (OSError, RuntimeError, ValueError):
        # ``resolve`` reports a symlink loop as ``RuntimeError`` on some
        # supported Pythons (>=3.11) and as ``OSError`` on others; an
        # unresolvable key is kept verbatim so it can never be mistaken for
        # the current root, and a hand-edited bucket still cannot crash a
        # config load.
        return value


def _kind(value: object) -> str:
    return "null" if value is None else type(value).__name__


def _looks_like_envelope(raw: dict[Any, Any]) -> bool:
    """True when a document uses a reserved key as a bucket.

    A legacy flat map may legitimately contain a *path* named ``projects`` or
    ``global`` (as a string zone), and refusing that would silently drop an
    upgrade's existing scope.  Only a nested object under one of those names
    proves the document is an envelope -- or an envelope missing its version,
    which this build must not guess at.
    """
    return isinstance(raw.get("projects"), dict) or isinstance(
        raw.get("global"), dict
    )


def _is_envelope_candidate(raw: dict[Any, Any]) -> bool:
    """True when the ``version`` value is a marker, not a path entry.

    ``version`` is a legitimate project-relative file name, so a *string*
    value alone is just a zone (``{"version": "vendor"}`` is a legacy map).
    Two shapes prove it is the envelope marker instead: a non-string value,
    which cannot be a legacy zone, and a string value beside a nested
    ``projects``/``global`` bucket, which a legacy map cannot contain.  Both
    are then interpreted -- or quarantined when the version is unknown -- as
    envelopes rather than half-read as path entries.
    """
    if "version" not in raw:
        return False
    version = raw["version"]
    return not isinstance(version, str) or _looks_like_envelope(raw)


def _read_zone_map(
    raw: dict[Any, Any], *, path: str, malformed: dict[str, str]
) -> dict[str, str]:
    """Copy a flat ``{rel_path: zone}`` map, reporting unparsable entries."""
    parsed: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key:
            malformed[f"{path}[{key!r}]"] = "path key must be a non-empty string"
            continue
        if not isinstance(value, str) or not value:
            malformed[f"{path}[{key!r}]"] = (
                f"zone must be a non-empty string, got {_kind(value)}"
            )
            continue
        parsed[key] = value
    return parsed


def _read_envelope(
    raw: dict[str, Any], malformed: dict[str, str]
) -> tuple[dict[str, str], dict[str, dict[str, str]] | None]:
    """Parse a versioned document into ``(global, project buckets)``.

    Returns ``(global, None)`` for a version this build does not know: the
    envelope's meaning is unknown, so nothing in it applies.
    """
    version = raw.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != _VERSION:
        malformed["version"] = (
            f"unsupported zone_overrides version {version!r}; "
            f"expected {_VERSION}"
        )
        return {}, None

    for key in raw:
        if key not in _ENVELOPE_KEYS:
            malformed[f"keys[{key!r}]"] = (
                "unknown key in the version-2 zone_overrides envelope"
            )

    buckets: dict[str, dict[str, str]] = {}
    projects = raw.get("projects", _MISSING)
    if projects is not _MISSING:
        if not isinstance(projects, dict):
            malformed["projects"] = (
                "expected an object of project root to path map, "
                f"got {_kind(projects)}"
            )
        else:
            for project_key, bucket in projects.items():
                if not isinstance(project_key, str) or not project_key:
                    malformed[f"projects[{project_key!r}]"] = (
                        "project root must be a non-empty string"
                    )
                    continue
                if not isinstance(bucket, dict):
                    malformed[f"projects[{project_key!r}]"] = (
                        "expected a path-to-zone object, "
                        f"got {_kind(bucket)}"
                    )
                    continue
                parsed = _read_zone_map(
                    bucket,
                    path=f"projects[{project_key!r}]",
                    malformed=malformed,
                )
                if parsed:
                    buckets[project_key] = parsed

    explicit_global = raw.get("global", _MISSING)
    if explicit_global is _MISSING:
        global_map: dict[str, str] = {}
    elif not isinstance(explicit_global, dict):
        malformed["global"] = (
            f"expected a path-to-zone object, got {_kind(explicit_global)}"
        )
        global_map = {}
    else:
        global_map = _read_zone_map(explicit_global, path="global", malformed=malformed)

    return global_map, buckets


def read_zone_overrides(
    raw: object, *, project_root: Path | str | None = None
) -> ZoneOverrideView:
    """Parse one ``zone_overrides`` value into its project-aware view.

    Pure: the argument is never mutated and nothing is written.  ``None`` is
    the documented "no overrides" spelling and yields a clean empty view.
    Everything else that cannot be parsed is reported in ``malformed`` and
    skipped, entry by entry, so one bad value does not discard the rest.
    """
    root_key = canonical_project_key(project_root=project_root)
    malformed: dict[str, str] = {}
    explicit_global: dict[str, str] = {}
    legacy: dict[str, str] = {}
    buckets: dict[str, dict[str, str]] | None = {}

    if raw is None:
        pass
    elif not isinstance(raw, dict):
        malformed["root"] = f"expected an object, got {_kind(raw)}"
    elif _is_envelope_candidate(raw):
        explicit_global, buckets = _read_envelope(raw, malformed)
    elif _looks_like_envelope(raw):
        # Envelope-shaped without a version: interpreting the reserved keys as
        # legacy path entries would silently turn a future shape into zones.
        malformed["version"] = (
            "envelope keys are present but version is missing; expected a "
            "legacy flat {path: zone} map or the version-2 envelope"
        )
        buckets = None
    else:
        legacy = _read_zone_map(raw, path="legacy", malformed=malformed)

    project: dict[str, str] = {}
    other_projects: dict[str, dict[str, str]] = {}
    exact_bucket: dict[str, str] | None = None

    for bucket_key, bucket in (buckets or {}).items():
        canonical = _canonical_stored_project_key(bucket_key)
        if canonical == root_key:
            project.update(bucket)
            if bucket_key == root_key:
                exact_bucket = bucket
        else:
            # Two spellings of one other checkout are one identity; later
            # entries win, exactly as they would inside a single bucket.
            other_projects.setdefault(canonical, {}).update(bucket)
    if exact_bucket is not None:
        # The canonical bucket is the one this build writes; if a hand-edited
        # alias also names the root, the canonical spelling wins.
        project.update(exact_bucket)

    effective = {**legacy, **explicit_global, **project}
    return ZoneOverrideView(
        effective=effective,
        project=project,
        global_=explicit_global,
        legacy=legacy,
        other_projects=other_projects,
        malformed=malformed,
    )


def _strict_zone_map(value: object, *, field: str) -> dict[str, str]:
    """Copy a flat map for a write, refusing anything that cannot round-trip."""
    if value is _MISSING:
        return {}
    if not isinstance(value, dict):
        raise ZoneOverrideFormatError(
            f"zone_overrides.{field} must be an object of path to zone, "
            f"got {_kind(value)}"
        )
    parsed: dict[str, str] = {}
    for key, zone in value.items():
        if not isinstance(key, str) or not key:
            raise ZoneOverrideFormatError(
                f"zone_overrides.{field} has a non-string path key: {key!r}"
            )
        if not isinstance(zone, str) or not zone:
            raise ZoneOverrideFormatError(
                f"zone_overrides.{field}[{key!r}] must be a non-empty string "
                f"zone, got {_kind(zone)}"
            )
        parsed[key] = zone
    return parsed


def _strict_buckets(value: object) -> dict[str, dict[str, str]]:
    """Copy every project bucket for a write, refusing malformed buckets."""
    if value is _MISSING:
        return {}
    if not isinstance(value, dict):
        raise ZoneOverrideFormatError(
            "zone_overrides.projects must be an object of project root to "
            f"path-to-zone map, got {_kind(value)}"
        )
    buckets: dict[str, dict[str, str]] = {}
    for project_key, bucket in value.items():
        if not isinstance(project_key, str) or not project_key:
            raise ZoneOverrideFormatError(
                "zone_overrides.projects has a non-string project root: "
                f"{project_key!r}"
            )
        if not isinstance(bucket, dict):
            raise ZoneOverrideFormatError(
                f"zone_overrides.projects[{project_key!r}] must be an object, "
                f"got {_kind(bucket)}"
            )
        buckets[project_key] = _strict_zone_map(
            bucket, field=f"projects[{project_key!r}]"
        )
    return buckets


def _normalized_envelope(raw: object) -> dict[str, Any]:
    """Return a fresh version-2 envelope, or raise on data it cannot keep.

    ``None`` and an empty document are the only absent spellings.  A legacy
    flat map is normalised to ``global`` (its effective scope), not to the
    current project: an upgrade must not silently rebind an override.
    """
    if raw is None:
        return {"version": _VERSION, "projects": {}, "global": {}}
    if not isinstance(raw, dict):
        raise ZoneOverrideFormatError(
            "zone_overrides must be a JSON object or null, "
            f"got {_kind(raw)}"
        )

    if _is_envelope_candidate(raw):
        version = raw["version"]
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != _VERSION
        ):
            raise ZoneOverrideFormatError(
                f"unsupported zone_overrides version {version!r}; "
                f"expected {_VERSION}"
            )
        unknown = sorted(str(key) for key in raw if key not in _ENVELOPE_KEYS)
        if unknown:
            raise ZoneOverrideFormatError(
                "zone_overrides has unknown envelope key(s) "
                f"{', '.join(unknown)}; refusing to drop data this build "
                "does not understand"
            )
        return {
            "version": _VERSION,
            "projects": _strict_buckets(raw.get("projects", _MISSING)),
            "global": _strict_zone_map(
                raw.get("global", _MISSING), field="global"
            ),
        }

    if _looks_like_envelope(raw):
        raise ZoneOverrideFormatError(
            "zone_overrides has envelope keys without a version; refusing to "
            "guess whether they are path entries or project buckets"
        )

    return {
        "version": _VERSION,
        "projects": {},
        "global": _strict_zone_map(raw, field="legacy"),
    }


def _take_current_project_bucket(
    projects: dict[str, dict[str, str]], root_key: str
) -> dict[str, str]:
    """Remove every bucket naming *root_key* and return their merged entries.

    A hand-edited document can spell the current root more than once
    (``/repo`` and ``/repo/pkg/..``, or a symlink).  A write that only touched
    the canonical spelling would leave the alias behind, and the read seam --
    where the canonical spelling wins -- could then shadow the value the
    operator just set.  So every mutation first folds the aliases into one
    bucket: insertion order applies, then the exact canonical spelling wins
    conflicts, matching :func:`read_zone_overrides`.

    Only absolute paths resolved through the one identity function are folded;
    a relative or unresolvable bucket key is left exactly where it is.
    """
    merged: dict[str, str] = {}
    exact: dict[str, str] | None = None
    for bucket_key in list(projects):
        if _canonical_stored_project_key(bucket_key) != root_key:
            continue
        bucket = projects.pop(bucket_key)
        if bucket_key == root_key:
            exact = bucket
        else:
            merged.update(bucket)
    if exact is not None:
        merged.update(exact)
    return merged


def _require_text(value: object, *, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{what} must be a non-empty string, got {value!r}")
    return value


def write_zone_override(
    raw: object,
    key: str,
    zone: str,
    *,
    project_root: Path | str | None = None,
) -> dict[str, Any]:
    """Return a version-2 document with one entry set in the current project.

    A relative path already set globally is shadowed, not overwritten: the
    global entry stays readable for every other project and reappears when the
    project entry is removed.  Other projects' buckets are preserved verbatim.
    """
    key = _require_text(key, what="zone override path")
    zone = _require_text(zone, what="zone")
    document = _normalized_envelope(raw)
    root_key = canonical_project_key(project_root=project_root)
    projects: dict[str, dict[str, str]] = document["projects"]
    bucket = _take_current_project_bucket(projects, root_key)
    bucket[key] = zone
    projects[root_key] = bucket
    return document


def remove_zone_override(
    raw: object,
    key: str,
    *,
    project_root: Path | str | None = None,
    global_scope: bool = False,
) -> ZoneOverrideRemoval:
    """Return a version-2 document with one entry removed from one scope.

    Project scope removes only the current project's entry -- never another
    project's, even when this project has no entry for *key* (that case raises
    :class:`ZoneOverrideNotFoundError`).  ``global_scope=True`` removes exactly
    one global entry, disclosing the cross-project effect to the caller through
    ``removed_global``.
    """
    key = _require_text(key, what="zone override path")
    document = _normalized_envelope(raw)
    root_key = canonical_project_key(project_root=project_root)
    projects: dict[str, dict[str, str]] = document["projects"]
    global_map: dict[str, str] = document["global"]

    # Every mutation folds alias spellings of the current root first, so the
    # document this write returns has one bucket per identity (see
    # ``_take_current_project_bucket``).
    bucket = _take_current_project_bucket(projects, root_key)

    removed_project: str | None = None
    removed_global: str | None = None
    if global_scope:
        if key not in global_map:
            raise ZoneOverrideNotFoundError(
                f"no global zone override for {key!r}"
            )
        removed_global = global_map.pop(key)
    else:
        if key not in bucket:
            hint = (
                f"; a global override {global_map[key]!r} still applies -- use "
                "`--global` to remove it or `zone adopt` to move it here"
                if key in global_map
                else ""
            )
            raise ZoneOverrideNotFoundError(
                f"no zone override for {key!r} in project {root_key}{hint}"
            )
        removed_project = bucket.pop(key)
    if bucket:
        # An empty bucket is not a decision; dropping it keeps an envelope
        # from accumulating dead roots as checkouts move.
        projects[root_key] = bucket

    return ZoneOverrideRemoval(
        document=document,
        removed_project=removed_project,
        removed_global=removed_global,
        remaining_global=global_map.get(key),
    )


def adopt_zone_override(
    raw: object,
    key: str,
    *,
    project_root: Path | str | None = None,
) -> dict[str, Any]:
    """Move one global entry into the current project's bucket.

    This is the explicit upgrade route for a legacy/global entry: the caller
    can disclose that every other project stops inheriting it.  Refuses when
    no global entry exists (:class:`ZoneOverrideNotFoundError`) or when the
    project already defines the path (:class:`ZoneOverrideConflictError`, even
    for an identical zone -- clear the project entry first so the move is one
    unambiguous decision).  Other projects' buckets are preserved verbatim.
    """
    key = _require_text(key, what="zone override path")
    document = _normalized_envelope(raw)
    root_key = canonical_project_key(project_root=project_root)
    projects: dict[str, dict[str, str]] = document["projects"]
    global_map: dict[str, str] = document["global"]

    bucket = _take_current_project_bucket(projects, root_key)
    if key in bucket:
        raise ZoneOverrideConflictError(
            f"project {root_key} already overrides {key!r} as "
            f"{bucket[key]!r}; clear it before adopting the global entry"
        )
    if key not in global_map:
        raise ZoneOverrideNotFoundError(
            f"no global zone override for {key!r} to adopt"
        )
    bucket[key] = global_map.pop(key)
    projects[root_key] = bucket
    return document


def zone_overrides_empty(raw: object) -> bool:
    """True when *raw* carries no override at all.

    Used by the repository-scope warning so an upgrade that wrote an empty
    version-2 envelope is not reported as a repository lever.  Malformed data
    is deliberately **not** empty: unparsable content is something the
    operator should be told about, not silently equated with "no setting".
    """
    view = read_zone_overrides(raw)
    return not (view.effective or view.other_projects or view.malformed)


__all__ = [
    "ZoneOverrideConflictError",
    "ZoneOverrideFormatError",
    "ZoneOverrideNotFoundError",
    "ZoneOverrideRemoval",
    "ZoneOverrideView",
    "adopt_zone_override",
    "canonical_project_key",
    "read_zone_overrides",
    "remove_zone_override",
    "write_zone_override",
    "zone_overrides_empty",
]
