"""Load and validate review dimension payloads from JSON data files."""

from __future__ import annotations

import copy
import json
import logging
import os
from functools import lru_cache
from pathlib import Path

from amussis.base.config.dimension_trust import (
    project_dimensions_path,
    read_verified_dimension_overlay,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import ReviewDimensionDataError
from amussis.intelligence.review.dimensions.validation import (
    parse_dimensions_payload,
    validate_canonical_dimension_name,
)

logger = logging.getLogger(__name__)

_LANG_DIR = Path(__file__).resolve().parents[3] / "languages"
_LANG_DATA_SUBDIR = "review_data"
_DATA_DIR = _LANG_DIR / "_framework" / _LANG_DATA_SUBDIR

_DIMENSIONS_FILE = "dimensions.json"


def _parse_json_payload_bytes(raw_bytes: bytes, *, context: str) -> dict:
    """Decode and parse a JSON object payload from verified *raw_bytes*."""
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"Unable to read dimensions payload: {context}") from exc

    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"Invalid JSON in dimensions payload: {context}") from exc

    if not isinstance(payload, dict):
        raise ValueError(f"Dimensions payload must be a JSON object: {context}")
    return payload


def _load_json_payload_from_path(path: Path) -> dict:
    """Load a JSON payload from *path* and return a dict."""
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise RuntimeError(f"Unable to read dimensions payload: {path}") from exc
    return _parse_json_payload_bytes(raw_bytes, context=str(path))


def _lang_payload_path(lang_name: str, filename: str) -> Path:
    """Resolve the per-language review payload path."""
    if not lang_name or ".." in lang_name or "/" in lang_name or "\\" in lang_name:
        raise ValueError(f"Invalid language name: {lang_name!r}")
    candidate = (_LANG_DIR / lang_name / _LANG_DATA_SUBDIR / filename).resolve()
    if not candidate.is_relative_to(_LANG_DIR.resolve()):
        raise ValueError(f"Language payload path escapes languages directory: {lang_name!r}")
    return candidate


def _override_filename(filename: str) -> str:
    """Convert ``foo.json`` to ``foo.override.json``."""
    if not filename.endswith(".json"):
        return f"{filename}.override.json"
    return f"{filename[:-5]}.override.json"


def _load_json_payload(filename: str) -> dict:
    """Load a JSON payload from the shared language review-data directory."""
    return _load_json_payload_from_path(_DATA_DIR / filename)


def _validate_optional_string_list(value: object, *, context: str) -> list[str]:
    """Validate an optional list of dimension names (empty allowed).

    Every use of this helper is a dimension-name list (append/remove lists and
    the prompt-remove list), so names are enforced canonical here: a raw
    spelling in a remove list would silently remove nothing (the pop misses the
    canonical key), which is the same spelling-divergence class the payload
    validator closes for the scored list and prompt map.
    """
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{context} must be a list of strings")
    out: list[str] = []
    for idx, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{context}[{idx}] must be a non-empty string")
        validate_canonical_dimension_name(item, context=f"{context}[{idx}]")
        out.append(item)
    return out


def _validate_override_payload(
    override_payload: object, *, dims_key: str, context: str
) -> dict:
    if not isinstance(override_payload, dict):
        raise ValueError(f"{context} must be a JSON object")

    allowed = {
        dims_key,
        f"{dims_key}_append",
        f"{dims_key}_remove",
        "dimension_prompts",
        "dimension_prompts_remove",
        "system_prompt",
        "system_prompt_append",
    }
    extra = sorted(set(override_payload) - allowed)
    if extra:
        raise ValueError(f"{context} has unsupported keys: {extra}")
    return override_payload


def _apply_dimension_list_override(
    out: dict, override_payload: dict, *, dims_key: str, context: str
) -> None:
    if dims_key in override_payload:
        out[dims_key] = override_payload[dims_key]

    dims = list(out.get(dims_key, []))
    dims_seen = {dim for dim in dims if isinstance(dim, str)}
    for dim in _validate_optional_string_list(
        override_payload.get(f"{dims_key}_append"),
        context=f"{context}.{dims_key}_append",
    ):
        if dim not in dims_seen:
            dims_seen.add(dim)
            dims.append(dim)

    remove_dims = set(
        _validate_optional_string_list(
            override_payload.get(f"{dims_key}_remove"),
            context=f"{context}.{dims_key}_remove",
        )
    )
    if remove_dims:
        dims = [dim for dim in dims if dim not in remove_dims]
    out[dims_key] = dims


def _apply_prompt_override(
    out: dict, override_payload: dict, *, context: str
) -> None:
    if "dimension_prompts" in override_payload:
        prompt_overrides = override_payload["dimension_prompts"]
        if not isinstance(prompt_overrides, dict):
            raise ValueError(f"{context}.dimension_prompts must be an object")
        prompts = dict(out.get("dimension_prompts", {}))
        prompts.update(prompt_overrides)
        out["dimension_prompts"] = prompts

    remove_prompts = _validate_optional_string_list(
        override_payload.get("dimension_prompts_remove"),
        context=f"{context}.dimension_prompts_remove",
    )
    if remove_prompts:
        prompts = dict(out.get("dimension_prompts", {}))
        for dim_name in remove_prompts:
            prompts.pop(dim_name, None)
        out["dimension_prompts"] = prompts


def _apply_system_prompt_override(
    out: dict, override_payload: dict, *, context: str
) -> None:
    if "system_prompt" in override_payload:
        out["system_prompt"] = override_payload["system_prompt"]
    if "system_prompt_append" in override_payload:
        suffix = override_payload["system_prompt_append"]
        if not isinstance(suffix, str):
            raise ValueError(f"{context}.system_prompt_append must be a string")
        current = out.get("system_prompt", "")
        sep = "\n\n" if current and suffix else ""
        out["system_prompt"] = f"{current}{sep}{suffix}"


def _apply_dimensions_override(
    base_payload: dict,
    override_payload: object,
    *,
    dims_key: str,
    context: str,
) -> dict:
    """Apply a language or project-local override payload to a base payload."""
    validated = _validate_override_payload(
        override_payload, dims_key=dims_key, context=context
    )
    out = copy.deepcopy(base_payload)
    _apply_dimension_list_override(
        out, validated, dims_key=dims_key, context=context
    )
    _apply_prompt_override(out, validated, context=context)
    _apply_system_prompt_override(out, validated, context=context)
    return out


def _load_payload_for_lang(
    lang_name: str,
    filename: str,
    *,
    dims_key: str,
) -> tuple[dict, str]:
    """Load payload for a language using shared-base + optional language overlay.

    Resolution order:
    1) Start from shared base payload in ``lang/framework/review_data``.
    2) If language override payload exists, patch the selected base.
    """
    base_payload = _load_json_payload(filename)
    context = filename

    if not lang_name:
        return base_payload, context

    lang_override_path = _lang_payload_path(lang_name, _override_filename(filename))
    if lang_override_path.is_file():
        override_payload = _load_json_payload_from_path(lang_override_path)
        base_payload = _apply_dimensions_override(
            base_payload,
            override_payload,
            dims_key=dims_key,
            context=str(lang_override_path),
        )
        context = f"{context} + {lang_override_path}"

    return base_payload, context


def _resolve_trusted_project_overlay(
    project_root: Path | None = None,
) -> tuple[str, str, bytes]:
    """Return ``(resolved_path, sha256, verified_bytes)`` for a trusted overlay, else empty.

    If ``.amussis/dimensions.json`` exists in the project tree but is not
    pinned (or its bytes changed since pinning), log a clear warning and skip
    it so untrusted repository overlays are never loaded.
    """
    try:
        root = project_root if project_root is not None else get_project_root()
    except (OSError, RuntimeError):
        return "", "", b""
    overlay_path = project_dimensions_path(Path(root))
    if not os.path.lexists(overlay_path):
        return "", "", b""

    verified_bytes, digest, reason = read_verified_dimension_overlay(
        overlay_path, Path(root)
    )
    if verified_bytes is not None and digest:
        return str(overlay_path.resolve()), digest, verified_bytes

    if reason == "unpinned":
        logger.warning(
            "Skipping untrusted project dimension overlay %s (not pinned in "
            "operator config). Review the file and pin it with "
            "`amussis review --trust-dimensions %s`.",
            overlay_path,
            overlay_path,
        )
    elif reason == "changed":
        logger.warning(
            "Skipping project dimension overlay %s — its contents changed "
            "since it was pinned. Review the change and re-pin with "
            "`amussis review --trust-dimensions %s`.",
            overlay_path,
            overlay_path,
        )
    else:
        logger.warning(
            "Skipping project dimension overlay %s (%s).",
            overlay_path,
            reason,
        )
    return "", "", b""


@lru_cache(maxsize=1)
def load_dimensions() -> tuple[list[str], dict[str, dict[str, object]], str]:
    """Load and validate the unified review dimension definitions."""
    try:
        payload = _load_json_payload(_DIMENSIONS_FILE)
        return parse_dimensions_payload(
            payload, context_prefix=_DIMENSIONS_FILE
        )
    except (ValueError, RuntimeError) as exc:
        raise ReviewDimensionDataError(str(exc)) from exc


@lru_cache(maxsize=16)
def _load_dimensions_for_lang_cached(
    lang_name: str,
    overlay_path_str: str,
    overlay_digest: str,
    overlay_bytes: bytes,
) -> tuple[list[str], dict[str, dict[str, object]], str]:
    """Cached implementation of :func:`load_dimensions_for_lang`."""
    del overlay_digest  # part of the cache key so content edits never serve stale overlays
    try:
        payload, context = _load_payload_for_lang(
            lang_name,
            _DIMENSIONS_FILE,
            dims_key="default_dimensions",
        )
        if overlay_path_str and overlay_bytes:
            overlay_payload = _parse_json_payload_bytes(
                overlay_bytes, context=overlay_path_str
            )
            payload = _apply_dimensions_override(
                payload,
                overlay_payload,
                dims_key="default_dimensions",
                context=overlay_path_str,
            )
            context = f"{context} + {overlay_path_str}"
        return parse_dimensions_payload(payload, context_prefix=context)
    except (ValueError, RuntimeError) as exc:
        raise ReviewDimensionDataError(str(exc)) from exc


def load_dimensions_for_lang(
    lang_name: str,
    *,
    project_root: Path | None = None,
) -> tuple[list[str], dict[str, dict[str, object]], str]:
    """Load unified review dimensions for a language (with lang + trusted project overlay)."""
    overlay_path_str, overlay_digest, overlay_bytes = _resolve_trusted_project_overlay(
        project_root
    )
    return _load_dimensions_for_lang_cached(
        lang_name, overlay_path_str, overlay_digest, overlay_bytes
    )


load_dimensions_for_lang.cache_clear = _load_dimensions_for_lang_cached.cache_clear  # type: ignore[attr-defined]
load_dimensions_for_lang.cache_info = _load_dimensions_for_lang_cached.cache_info  # type: ignore[attr-defined]


def scored_dimensions_for_lang(lang_name: str) -> list[str]:
    """Return the dimensions one language scores, in payload order.

    This is the scoring whitelist, and the single answer every door that
    accepts a dimension name must give: the scorecard is built from
    ``load_dimensions_for_lang(lang)[0]`` and the subjective pool drops every
    assessment whose key is outside that set. A door that accepts a different
    set accepts a name no scoring path reads -- a score stored and never
    counted.

    The prompt map (``load_dimensions_for_lang(lang)[1]``) is not a
    whitelist of scoreable dimensions: an override may carry a rubric for a
    name the language does not score, so only the dimension list gates
    scoring.

    An unknown language name falls back to the shared base payload -- the
    per-language override is optional -- so this returns the base dimension
    set, not ``[]``. Only a blank or non-str name yields ``[]``; a payload
    that fails to load raises (a corrupt override must not silently disable
    every whitelist: the doors fail closed on a broken install, and the
    hand-edited file named in the error is the fix).
    """
    if not isinstance(lang_name, str) or not lang_name.strip():
        return []
    dims, _prompts, _system_prompt = load_dimensions_for_lang(lang_name.strip())
    return list(dims)
