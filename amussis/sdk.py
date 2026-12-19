"""Public Detector & Language Plugin SDK for Amussis.

Pure Python 3.11+ stdlib leaf module (zero internal Amussis imports) defining
the stable plugin boundary, manifest validation, and fail-closed
``importlib.metadata.entry_points`` discovery.
"""

from __future__ import annotations

import importlib.metadata
from importlib.metadata import EntryPoint
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from typing import cast, Literal, Protocol, runtime_checkable

SDK_API_VERSION = "0.1.2"
DETECTOR_ENTRYPOINT_GROUP = "amussis.detectors"
LANGUAGE_ENTRYPOINT_GROUP = "amussis.languages"

_VALID_KINDS = frozenset({"detector", "language"})
_NAME_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SDK_COMPAT_LINE = ".".join(SDK_API_VERSION.split(".")[:2])
_SDK_COMPAT_RE = re.compile(rf"^{re.escape(_SDK_COMPAT_LINE)}(?:\.\d+)?$")


@dataclass(frozen=True, slots=True)
class PluginFinding:
    """Immutable finding emitted by an external detector plugin."""

    detector: str
    file: str
    line: int
    summary: str
    tier: int = 3
    confidence: str = "medium"
    detail: dict[str, object] = field(default_factory=dict)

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
            "detail": dict(self.detail),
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
    """Runtime-checkable protocol for external Amussis detector plugins."""

    manifest: PluginManifest

    def run(self, files: Sequence[str], *, root: str) -> Sequence[PluginFinding]: ...


@runtime_checkable
class LanguageAdapterPlugin(Protocol):
    """Runtime-checkable protocol for external Amussis language adapter plugins."""

    manifest: PluginManifest
    extensions: tuple[str, ...]

    def detect_files(self, root: str) -> Sequence[str]: ...


def validate_plugin_manifest(manifest: PluginManifest) -> list[str]:
    """Validate a plugin manifest against the SDK contract.

    Returns a list of human-readable validation error strings; an empty list
    indicates a valid manifest.
    """
    errors: list[str] = []

    if not isinstance(manifest.name, str) or not _NAME_SLUG_RE.fullmatch(manifest.name):
        errors.append(
            "manifest.name must be a lowercase slug matching ^[a-z0-9][a-z0-9_-]{0,63}$"
        )

    if not isinstance(manifest.version, str) or not manifest.version.strip():
        errors.append("manifest.version must be a non-empty string")

    if not isinstance(manifest.sdk_version, str) or not _SDK_COMPAT_RE.fullmatch(
        manifest.sdk_version.strip()
    ):
        errors.append(
            f"manifest.sdk_version {manifest.sdk_version!r} is incompatible with "
            f"SDK compatibility line {_SDK_COMPAT_LINE}.x "
            f"(current SDK_API_VERSION={SDK_API_VERSION!r})"
        )

    if not isinstance(manifest.kind, str) or manifest.kind not in _VALID_KINDS:
        errors.append(
            f"manifest.kind must be one of {sorted(_VALID_KINDS)}, got {manifest.kind!r}"
        )

    return errors


def _validate_loaded_plugin(candidate: object, group: str) -> str | None:
    """Validate a loaded plugin object against SDK protocols and manifest."""
    if group == DETECTOR_ENTRYPOINT_GROUP:
        if not isinstance(candidate, DetectorPlugin):
            return (
                f"TypeError: loaded object {type(candidate).__name__} does not "
                "implement DetectorPlugin"
            )
    elif group == LANGUAGE_ENTRYPOINT_GROUP:
        if not isinstance(candidate, LanguageAdapterPlugin):
            return (
                f"TypeError: loaded object {type(candidate).__name__} does not "
                "implement LanguageAdapterPlugin"
            )
    elif not isinstance(candidate, (DetectorPlugin, LanguageAdapterPlugin)):
        return (
            f"TypeError: loaded object {type(candidate).__name__} does not "
            "implement DetectorPlugin or LanguageAdapterPlugin"
        )

    if hasattr(candidate, "manifest"):
        manifest = getattr(candidate, "manifest")
        if not isinstance(manifest, PluginManifest):
            return (
                f"ValueError: plugin manifest must be PluginManifest, "
                f"got {type(manifest).__name__}"
            )
        manifest_errors = validate_plugin_manifest(manifest)
        if manifest_errors:
            return f"ValueError: invalid plugin manifest: {'; '.join(manifest_errors)}"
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
    if trusted_names is not None:
        if isinstance(trusted_names, (str, bytes, bytearray)):
            raise TypeError(
                "trusted_names must be a collection of plugin names, not str/bytes"
            )
        trusted_set = frozenset(trusted_names)
    else:
        trusted_set = frozenset()

    try:
        raw_discovered = list(importlib.metadata.entry_points(group=group))
    except Exception as exc:  # noqa: BLE001 — malformed metadata must not crash discovery
        return [
            _discovery_error_descriptor(
                group,
                exc,
                context="entry-point enumeration",
            )
        ]

    discovered: list[tuple[str, str, object, object]] = []
    descriptors: list[dict[str, object]] = []
    for ep in raw_discovered:
        try:
            name = ep.name
            value = ep.value
            ep_group = getattr(ep, "group", group)
            if not isinstance(name, str) or not isinstance(value, str):
                raise TypeError(
                    f"entry point metadata fields must be strings, got "
                    f"name={name!r}, value={value!r}"
                )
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

    try:
        discovered.sort(key=lambda item: (item[0], item[1]))
    except Exception as exc:  # noqa: BLE001 — isolate malformed sort metadata
        descriptors.append(
            _discovery_error_descriptor(group, exc, context="entry-point sorting")
        )
        discovered = []

    name_counts: dict[str, int] = {}
    for name, _value, _ep_group, _ep in discovered:
        name_counts[name] = name_counts.get(name, 0) + 1

    for name, value, ep_group, ep_entry in discovered:
        ep = cast(EntryPoint, ep_entry)
        duplicate = name_counts.get(name, 0) > 1
        is_trusted = (
            not duplicate
            and trusted_names is not None
            and name in trusted_set
        )
        loaded: object = None
        error: str | None = None
        if duplicate:
            error = (
                f"ValueError: duplicate entry point name {name!r} in group "
                f"{ep_group!r}; refusing to load ambiguous plugin"
            )
        elif is_trusted:
            try:
                candidate = ep.load()
                validation_error = _validate_loaded_plugin(candidate, str(ep_group))
            except Exception as exc:  # noqa: BLE001 — isolate broken third-party plugins
                error = f"{type(exc).__name__}: {exc}"
            else:
                if validation_error is not None:
                    error = validation_error
                else:
                    loaded = candidate

        descriptors.append(
            {
                "name": name,
                "value": value,
                "group": ep_group,
                "trusted": is_trusted,
                "loaded": loaded,
                "error": error,
            }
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
