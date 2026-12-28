"""Pure parsing helpers extracted from zone_scope."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def _envelope_version_error(version: object, expected: int) -> str | None:
    if isinstance(version, bool) or not isinstance(version, int) or version != expected:
        return (
            f"unsupported zone_overrides version {version!r}; "
            f"expected {expected}"
        )
    return None


def _unknown_envelope_keys(
    raw: dict[Any, Any], known_keys: frozenset[str]
) -> list[Any]:
    return [key for key in raw if key not in known_keys]


def _unknown_envelope_keys_error(
    raw: dict[Any, Any], known_keys: frozenset[str]
) -> str | None:
    unknown = sorted(str(key) for key in raw if key not in known_keys)
    if not unknown:
        return None
    return (
        "zone_overrides has unknown envelope key(s) "
        f"{', '.join(unknown)}; refusing to drop data this build "
        "does not understand"
    )


def _read_project_bucket(
    project_key: Any,
    bucket: Any,
    buckets: dict[str, dict[str, str]],
    malformed: dict[str, str],
    *,
    kind: Callable[[object], str],
    parse_zone_map: Callable[..., dict[str, str]],
) -> None:
    if not isinstance(project_key, str) or not project_key:
        malformed[f"projects[{project_key!r}]"] = (
            "project root must be a non-empty string"
        )
        return
    if not isinstance(bucket, dict):
        malformed[f"projects[{project_key!r}]"] = (
            "expected a path-to-zone object, "
            f"got {kind(bucket)}"
        )
        return
    parsed = parse_zone_map(
        bucket,
        path=f"projects[{project_key!r}]",
        malformed=malformed,
    )
    if parsed:
        buckets[project_key] = parsed


def _read_project_buckets(
    projects: object,
    malformed: dict[str, str],
    *,
    missing: object,
    kind: Callable[[object], str],
    parse_zone_map: Callable[..., dict[str, str]],
) -> dict[str, dict[str, str]]:
    buckets: dict[str, dict[str, str]] = {}
    if projects is missing:
        return buckets
    if not isinstance(projects, dict):
        malformed["projects"] = (
            "expected an object of project root to path map, "
            f"got {kind(projects)}"
        )
        return buckets
    for project_key, bucket in projects.items():
        _read_project_bucket(
            project_key,
            bucket,
            buckets,
            malformed,
            kind=kind,
            parse_zone_map=parse_zone_map,
        )
    return buckets


def _read_global_map(
    explicit_global: object,
    malformed: dict[str, str],
    *,
    missing: object,
    kind: Callable[[object], str],
    parse_zone_map: Callable[..., dict[str, str]],
) -> dict[str, str]:
    if explicit_global is missing:
        return {}
    if not isinstance(explicit_global, dict):
        malformed["global"] = (
            f"expected a path-to-zone object, got {kind(explicit_global)}"
        )
        return {}
    return parse_zone_map(explicit_global, path="global", malformed=malformed)


def _accumulate_project_buckets(
    buckets: dict[str, dict[str, str]],
    *,
    root_key: str,
    canonicalize: Callable[[str], str],
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    project: dict[str, str] = {}
    other_projects: dict[str, dict[str, str]] = {}
    exact_bucket: dict[str, str] | None = None
    for bucket_key, bucket in buckets.items():
        canonical = canonicalize(bucket_key)
        if canonical == root_key:
            project.update(bucket)
            if bucket_key == root_key:
                exact_bucket = bucket
        else:
            other_projects.setdefault(canonical, {}).update(bucket)
    if exact_bucket is not None:
        project.update(exact_bucket)
    return project, other_projects
