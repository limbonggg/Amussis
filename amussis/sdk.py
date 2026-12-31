"""Public Detector & Language Plugin SDK for Amussis.

Pure Python 3.11+ stdlib leaf module (zero internal Amussis imports) defining
the stable plugin boundary, manifest validation, and fail-closed
``importlib.metadata.entry_points`` discovery.
"""

from __future__ import annotations

import copy
import importlib.metadata
from importlib.metadata import EntryPoint
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import cast, Literal, Protocol, runtime_checkable

SDK_API_VERSION = "0.1.2"
DETECTOR_ENTRYPOINT_GROUP = "amussis.detectors"
LANGUAGE_ENTRYPOINT_GROUP = "amussis.languages"

_VALID_KIND_ORDER = ("detector", "language")
_VALID_KINDS = frozenset(_VALID_KIND_ORDER)
_NAME_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SDK_COMPAT_LINE = ".".join(SDK_API_VERSION.split(".")[:2])
_SDK_COMPAT_RE = re.compile(rf"^{re.escape(_SDK_COMPAT_LINE)}(?:\.\d+)?$")


@dataclass(frozen=True, slots=True)
class PluginFinding:
    """Immutable finding emitted by an external detector plugin.

    ``detail`` is snapshotted on construction and again on serialization, so
    neither the constructor argument nor the returned payload aliases the
    finding's own (deeply nested) values.
    """

    detector: str
    file: str
    line: int
    summary: str
    tier: int = 3
    confidence: str = "medium"
    detail: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", copy.deepcopy(self.detail))

    def to_work_item_dict(self) -> dict[str, object]:
        """Serialize this finding to a work-item payload dictionary."""
        return {
            "detector": self.detector,
            "file": self.file,
            "line": self.line,
            "summary": self.summary,
            "tier": self.tier,
            "confidence": self.confidence,
            "status": "open",
            "detail": copy.deepcopy(self.detail),
        }


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """Declarative metadata describing an external detector or language plugin."""

    name: str
    version: str
    sdk_version: str
    kind: Literal["detector", "language"]
    languages: tuple[str, ...] = ()
    description: str = ""


@runtime_checkable
class DetectorPlugin(Protocol):
    """Runtime-checkable protocol for external Amussis detector plugins.

    Entry-point discovery additionally requires ``run`` to be callable.
    """

    manifest: PluginManifest

    def run(self, files: Sequence[str], *, root: str) -> Sequence[PluginFinding]: ...


@runtime_checkable
class LanguageAdapterPlugin(Protocol):
    """Runtime-checkable protocol for external Amussis language adapter plugins.

    Entry-point discovery additionally requires ``detect_files`` to be callable
    and ``extensions`` to be a tuple of non-empty strings.
    """

    manifest: PluginManifest
    extensions: tuple[str, ...]

    def detect_files(self, root: str) -> Sequence[str]: ...


def _manifest_name_error(name: object) -> str | None:
    if not isinstance(name, str) or not _NAME_SLUG_RE.fullmatch(name):
        return (
            "manifest.name must be a lowercase slug matching "
            "^[a-z0-9][a-z0-9_-]{0,63}$"
        )
    return None


def _manifest_version_error(version: object) -> str | None:
    if not isinstance(version, str) or not version.strip():
        return "manifest.version must be a non-empty string"
    return None


def _manifest_sdk_version_error(sdk_version: object) -> str | None:
    if not isinstance(sdk_version, str) or not _SDK_COMPAT_RE.fullmatch(
        sdk_version.strip()
    ):
        return (
            f"manifest.sdk_version {sdk_version!r} is incompatible with "
            f"SDK compatibility line {_SDK_COMPAT_LINE}.x "
            f"(current SDK_API_VERSION={SDK_API_VERSION!r})"
        )
    return None


def _manifest_kind_error(kind: object) -> str | None:
    # Membership against a tuple, not the frozenset: a ``str`` subclass with
    # ``__hash__ = None`` must produce an error string, not a TypeError.
    if not isinstance(kind, str) or not any(
        kind == valid for valid in _VALID_KIND_ORDER
    ):
        return f"manifest.kind must be one of {sorted(_VALID_KINDS)}, got {kind!r}"
    return None


def _manifest_languages_error(languages: object) -> str | None:
    if not isinstance(languages, tuple) or not all(
        isinstance(language, str) and language.strip() for language in languages
    ):
        return (
            "manifest.languages must be a tuple of non-empty language names, "
            f"got {languages!r}"
        )
    return None


def _manifest_description_error(description: object) -> str | None:
    if not isinstance(description, str):
        return f"manifest.description must be a string, got {description!r}"
    return None


def validate_plugin_manifest(manifest: PluginManifest) -> list[str]:
    """Validate a plugin manifest against the SDK contract.

    Returns a list of human-readable validation error strings; an empty list
    indicates a valid manifest.
    """
    errors: list[str] = []
    for error in (
        _manifest_name_error(manifest.name),
        _manifest_version_error(manifest.version),
        _manifest_sdk_version_error(manifest.sdk_version),
        _manifest_kind_error(manifest.kind),
        _manifest_languages_error(manifest.languages),
        _manifest_description_error(manifest.description),
    ):
        if error is not None:
            errors.append(error)
    return errors


def _callable_member_error(candidate: object, member: str) -> str | None:
    value = getattr(candidate, member, None)
    if callable(value):
        return None
    return (
        f"TypeError: loaded object {type(candidate).__name__}.{member} must be "
        f"callable, got {type(value).__name__}"
    )


def _language_member_error(candidate: object) -> str | None:
    member_error = _callable_member_error(candidate, "detect_files")
    if member_error is not None:
        return member_error
    extensions = getattr(candidate, "extensions", None)
    if isinstance(extensions, tuple) and all(
        isinstance(extension, str) and extension for extension in extensions
    ):
        return None
    return (
        f"TypeError: loaded object {type(candidate).__name__}.extensions must be "
        f"a tuple of non-empty strings, got {extensions!r}"
    )


def _protocol_validation_error(candidate: object, group: str) -> str | None:
    if group == DETECTOR_ENTRYPOINT_GROUP:
        if not isinstance(candidate, DetectorPlugin):
            return (
                f"TypeError: loaded object {type(candidate).__name__} does not "
                "implement DetectorPlugin"
            )
        return _callable_member_error(candidate, "run")
    if group == LANGUAGE_ENTRYPOINT_GROUP:
        if not isinstance(candidate, LanguageAdapterPlugin):
            return (
                f"TypeError: loaded object {type(candidate).__name__} does not "
                "implement LanguageAdapterPlugin"
            )
        return _language_member_error(candidate)
    if isinstance(candidate, DetectorPlugin):
        return _callable_member_error(candidate, "run")
    if isinstance(candidate, LanguageAdapterPlugin):
        return _language_member_error(candidate)
    return (
        f"TypeError: loaded object {type(candidate).__name__} does not "
        "implement DetectorPlugin or LanguageAdapterPlugin"
    )


def _manifest_group_kind_error(manifest: PluginManifest, group: str) -> str | None:
    if group == DETECTOR_ENTRYPOINT_GROUP and manifest.kind != "detector":
        return (
            f"ValueError: plugin manifest.kind must be 'detector' for group "
            f"{DETECTOR_ENTRYPOINT_GROUP!r}, got {manifest.kind!r}"
        )
    if group == LANGUAGE_ENTRYPOINT_GROUP and manifest.kind != "language":
        return (
            f"ValueError: plugin manifest.kind must be 'language' for group "
            f"{LANGUAGE_ENTRYPOINT_GROUP!r}, got {manifest.kind!r}"
        )
    return None


def _manifest_validation_error(candidate: object, group: str) -> str | None:
    if not hasattr(candidate, "manifest"):
        return None
    manifest = getattr(candidate, "manifest")
    if not isinstance(manifest, PluginManifest):
        return (
            f"ValueError: plugin manifest must be PluginManifest, "
            f"got {type(manifest).__name__}"
        )
    manifest_errors = validate_plugin_manifest(manifest)
    if manifest_errors:
        return f"ValueError: invalid plugin manifest: {'; '.join(manifest_errors)}"
    return _manifest_group_kind_error(manifest, group)


def _validate_loaded_plugin(candidate: object, group: str) -> str | None:
    """Validate a loaded plugin object against SDK protocols and manifest."""
    protocol_error = _protocol_validation_error(candidate, group)
    if protocol_error is not None:
        return protocol_error
    return _manifest_validation_error(candidate, group)


def _discovery_error_descriptor(
    group: str,
    exc: Exception,
    *,
    context: str = "entry-point metadata",
) -> dict[str, object]:
    """Return a fail-closed metadata-only descriptor for a discovery error."""
    return {
        "name": "<metadata-error>",
        "value": "",
        "group": group,
        "trusted": False,
        "loaded": None,
        "error": f"{type(exc).__name__}: {exc} ({context})",
    }


def _trusted_name_set(trusted_names: Collection[str] | None) -> frozenset[str]:
    if trusted_names is None:
        return frozenset()
    if isinstance(trusted_names, (str, bytes, bytearray)):
        raise TypeError(
            "trusted_names must be a collection of plugin names, not str/bytes"
        )
    return frozenset(trusted_names)


def _enumerate_entry_points(
    group: str,
) -> tuple[list[EntryPoint], dict[str, object] | None]:
    try:
        return list(importlib.metadata.entry_points(group=group)), None
    except Exception as exc:  # noqa: BLE001 — malformed metadata must not crash discovery
        return [], _discovery_error_descriptor(
            group,
            exc,
            context="entry-point enumeration",
        )


def _read_entry_point_metadata(
    ep: EntryPoint, group: str
) -> tuple[str, str, object]:
    name = ep.name
    value = ep.value
    ep_group = getattr(ep, "group", group)
    if not isinstance(name, str) or not isinstance(value, str):
        raise TypeError(
            f"entry point metadata fields must be strings, got "
            f"name={name!r}, value={value!r}"
        )
    return name, value, ep_group


def _collect_discovered_entry_points(
    raw_discovered: list[EntryPoint],
    group: str,
    descriptors: list[dict[str, object]],
) -> list[tuple[str, str, object, object]]:
    discovered: list[tuple[str, str, object, object]] = []
    for ep in raw_discovered:
        try:
            name, value, ep_group = _read_entry_point_metadata(ep, group)
        except Exception as exc:  # noqa: BLE001 — isolate malformed entry metadata
            descriptors.append(
                _discovery_error_descriptor(
                    group,
                    exc,
                    context="entry-point metadata",
                )
            )
            continue
        discovered.append((name, value, ep_group, ep))
    return discovered


def _sort_discovered_entry_points(
    discovered: list[tuple[str, str, object, object]],
    group: str,
    descriptors: list[dict[str, object]],
) -> list[tuple[str, str, object, object]]:
    try:
        discovered.sort(key=lambda item: (item[0], item[1]))
    except Exception as exc:  # noqa: BLE001 — isolate malformed sort metadata
        descriptors.append(
            _discovery_error_descriptor(group, exc, context="entry-point sorting")
        )
        return []
    return discovered


def _entry_point_name_counts(
    discovered: list[tuple[str, str, object, object]],
) -> dict[str, int]:
    name_counts: dict[str, int] = {}
    for name, _value, _ep_group, _ep in discovered:
        name_counts[name] = name_counts.get(name, 0) + 1
    return name_counts


def _load_plugin_candidate(
    ep: EntryPoint, ep_group: object
) -> tuple[object | None, str | None]:
    try:
        candidate = ep.load()
        validation_error = _validate_loaded_plugin(candidate, str(ep_group))
    except Exception as exc:  # noqa: BLE001 — isolate broken third-party plugins
        return None, f"{type(exc).__name__}: {exc}"
    if validation_error is not None:
        return None, validation_error
    return candidate, None


def _plugin_descriptor(
    name: str,
    value: str,
    ep_group: object,
    ep: EntryPoint,
    *,
    duplicate: bool,
    is_trusted: bool,
) -> dict[str, object]:
    loaded: object = None
    error: str | None = None
    if duplicate:
        error = (
            f"ValueError: duplicate entry point name {name!r} in group "
            f"{ep_group!r}; refusing to load ambiguous plugin"
        )
    elif is_trusted:
        loaded, error = _load_plugin_candidate(ep, ep_group)
    return {
        "name": name,
        "value": value,
        "group": ep_group,
        "trusted": is_trusted,
        "loaded": loaded,
        "error": error,
    }


def _is_trusted_entry(
    name: str,
    *,
    duplicate: bool,
    trusted_names: Collection[str] | None,
    trusted_set: frozenset[str],
) -> bool:
    return not duplicate and trusted_names is not None and name in trusted_set


def discover_entrypoint_plugins(
    group: str = DETECTOR_ENTRYPOINT_GROUP,
    *,
    trusted_names: Collection[str] | None = None,
) -> list[dict[str, object]]:
    """Discover installed entry-point plugins with fail-closed trust enforcement.

    Entry points are never imported or executed unless ``trusted_names`` is
    explicitly provided and contains ``ep.name``. Untrusted entry points are
    returned as metadata-only descriptors with ``trusted=False`` and
    ``loaded=None``. Malformed distribution metadata is isolated into an
    error descriptor; duplicate entry-point names are never trusted or loaded.
    """
    trusted_set = _trusted_name_set(trusted_names)
    raw, enum_error = _enumerate_entry_points(group)
    if enum_error is not None:
        return [enum_error]
    descriptors: list[dict[str, object]] = []
    discovered = _collect_discovered_entry_points(
        raw, group, descriptors
    )
    discovered = _sort_discovered_entry_points(discovered, group, descriptors)
    name_counts = _entry_point_name_counts(discovered)

    for name, value, ep_group, ep_entry in discovered:
        ep = cast(EntryPoint, ep_entry)
        duplicate = name_counts.get(name, 0) > 1
        is_trusted = _is_trusted_entry(
            name,
            duplicate=duplicate,
            trusted_names=trusted_names,
            trusted_set=trusted_set,
        )
        descriptors.append(
            _plugin_descriptor(
                name,
                value,
                ep_group,
                ep,
                duplicate=duplicate,
                is_trusted=is_trusted,
            )
        )

    return descriptors


__all__ = [
    "DETECTOR_ENTRYPOINT_GROUP",
    "LANGUAGE_ENTRYPOINT_GROUP",
    "SDK_API_VERSION",
    "DetectorPlugin",
    "LanguageAdapterPlugin",
    "PluginFinding",
    "PluginManifest",
    "discover_entrypoint_plugins",
    "validate_plugin_manifest",
]
