"""Detector-cache artifact (format v2): one ``cache.json``, keyed by language.

Split out of ``engine._state.persistence`` so the grandfathered facade
stays at its baseline; ``persistence`` re-exports both public functions.
The payloads are multi-megabyte and fully regenerable, so they live beside
the state file instead of inside the document every command parses.

On disk the envelope is language-first — ``detectors: {lang: {detector:
payload}}`` plus a fingerprint per language — so a python scan can skip
the write (and never rewrites typescript's subtree) when its own subtree
is unchanged. In memory the shape stays detector-first, exactly as
callers have always seen it: ``{detector: {lang: payload}}``. ``load``
without a language merges every subtree back detector-first and returns
the whole-envelope fingerprint; ``save`` without a language derives the
touched languages from the incoming detector slots and read-modify-writes
preserving untouched languages. A ``state-<lang>.json`` stem supplies the
language when the caller does not. Pre-v2 per-language files
(``cache-<lang>.json``) are simply orphaned — regenerable data, never
read again.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.discovery.backup_rotation import read_document_text
from amussis.engine._state.persistence_io import _is_json_backend_forced
from amussis.engine._state.persistence_paths import detector_cache_path
from amussis.engine._state.schema_scores import json_default
from amussis.engine._state.sqlite_support import is_sqlite_eligible, state_db_path

__all__ = ["load_detector_cache", "save_detector_cache"]

_DETECTOR_CACHE_FORMAT_VERSION = 2

logger = logging.getLogger(__name__)

# One caveat per state document per process: every scan loads this cache,
# and repeating the caveat per language would train operators to ignore it.
_CACHE_CAVEAT_LOGGED: set[Path] = set()


def _log_cache_caveat_beside_state(state_path: Path) -> None:
    """Log once at INFO that a loaded cache is no more trusted than the checkout.

    The cache fingerprint is computed over the cache's own payload, so it
    detects corruption but not tampering. A tree that ships both a state
    document and a cache can fabricate both consistently, so the caveat is
    attached whenever a non-empty cache loads beside persisted state.
    """
    candidates: list[Path] = []
    json_forced = _is_json_backend_forced()
    for root in (state_path, state_path.with_name("state.json")):
        candidates.append(root)
        if not json_forced and is_sqlite_eligible(root):
            candidates.append(state_db_path(root))
    state_document = next(
        (candidate for candidate in candidates if candidate.is_file()),
        None,
    )
    if state_document is None:
        return
    key = state_document.resolve()
    if key in _CACHE_CAVEAT_LOGGED:
        return
    _CACHE_CAVEAT_LOGGED.add(key)
    logger.info(
        "Loading detector cache %s beside persisted state %s: .amussis/ artifacts "
        "are input, not authority. The cache is validated only as JSON with the "
        "expected format version; its fingerprint is compared at save time to "
        "skip an unchanged rewrite, so it catches accidental corruption, not "
        "tampering. Results are only as trustworthy as the checkout that "
        "produced them.",
        detector_cache_path(state_path),
        state_document,
    )


def _lang_key(lang: str | None) -> str:
    return lang.strip().lower() if isinstance(lang, str) else ""


def _wanted_lang(state_path: Path, lang: str | None) -> str | None:
    """The single language this call targets, or None for the whole envelope."""
    if lang:
        return _lang_key(lang) or None
    stem = state_path.stem
    if stem.startswith("state-") and len(stem) > len("state-"):
        return stem[len("state-"):].strip().lower() or None
    return None


def _read_detector_envelope(path: Path) -> dict[str, Any]:
    """Parse the v2 envelope; a missing/unreadable/stale one reads as empty."""
    try:
        document = json.loads(read_document_text(path))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(document, dict) or document.get("version") != _DETECTOR_CACHE_FORMAT_VERSION:
        return {}
    detectors, fingerprints = document.get("detectors"), document.get("fingerprints")
    return {
        "detectors": detectors if isinstance(detectors, dict) else {},
        "fingerprints": fingerprints if isinstance(fingerprints, dict) else {},
    }


def _detector_fingerprint(detectors: Mapping[str, Any]) -> str:
    payload = json.dumps(detectors, sort_keys=True, separators=(",", ":"), default=json_default)
    return hashlib.blake2b(payload.encode("utf-8"), digest_size=16).hexdigest()


def _envelope_fingerprint(envelope: Mapping[str, Any]) -> str:
    return _detector_fingerprint(
        {
            "detectors": envelope.get("detectors", {}),
            "fingerprints": envelope.get("fingerprints", {}),
        }
    )


def _slots_by_lang(detectors: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Transpose detector-first slots to ``{lang: {detector: payload}}``.

    A slot that is not a language mapping (a flat legacy payload) cannot
    be attributed to a language and lands under the ``""`` key wholesale.
    """
    by_lang: dict[str, dict[str, Any]] = {}
    for detector, slots in detectors.items():
        if not isinstance(slots, Mapping):
            by_lang.setdefault("", {})[detector] = slots
            continue
        for lang, payload in slots.items():
            key = _lang_key(lang if isinstance(lang, str) else None)
            by_lang.setdefault(key, {})[detector] = payload
    return by_lang


def _detector_first(detectors: Mapping[str, Any]) -> dict[str, Any]:
    """Transpose ``{lang: {detector: payload}}`` back to detector-first."""
    merged: dict[str, Any] = {}
    flat = detectors.get("")
    if isinstance(flat, dict):
        merged.update(flat)
    for lang, subtree in detectors.items():
        if lang == "" or not isinstance(subtree, dict):
            continue
        for detector, payload in subtree.items():
            slots = merged.setdefault(detector, {})
            if isinstance(slots, dict):
                slots[lang] = payload
    return merged


def load_detector_cache(
    state_path: Path | None, lang: str | None = None
) -> tuple[dict[str, Any], str]:
    """Load detector-cache payloads detector-first, plus a fingerprint.

    With a language (explicit or from a ``state-<lang>`` stem) only that
    language's subtree is transposed back, and the returned fingerprint
    is that language's. Without one, every subtree merges detector-first
    and the fingerprint covers the whole envelope — the shape the scan
    workflow has always consumed. A missing, unreadable or stale-format
    artifact reads as ``({}, "")`` and the next scan recomputes. The
    cache is an optimization and never a correctness input.
    """
    if state_path is None:
        return {}, ""
    wanted = _wanted_lang(state_path, lang)
    envelope = _read_detector_envelope(detector_cache_path(state_path))
    detectors = envelope.get("detectors", {})
    fingerprints = envelope.get("fingerprints", {})
    if wanted is not None:
        subtree = detectors.get(wanted)
        fingerprint = fingerprints.get(wanted, "")
        if isinstance(subtree, dict) and subtree:
            _log_cache_caveat_beside_state(state_path)
        return (
            _detector_first({wanted: subtree}) if isinstance(subtree, dict) else {},
            fingerprint if isinstance(fingerprint, str) else "",
        )
    if not detectors:
        return {}, ""
    _log_cache_caveat_beside_state(state_path)
    return _detector_first(detectors), _envelope_fingerprint(envelope)


def _touched_languages(
    state_path: Path, detectors: Mapping[str, Any], lang: str | None
) -> tuple[str | None, dict[str, dict[str, Any]]]:
    wanted = _wanted_lang(state_path, lang)
    touched = _slots_by_lang(detectors)
    if wanted is not None:
        touched = {wanted: touched[wanted]} if wanted in touched else {}
    return wanted, touched


def _targeted_cache_unchanged(
    wanted: str,
    touched_fps: dict[str, str],
    all_detectors: dict[str, Any],
    fingerprints: dict[str, Any],
) -> str | None:
    if wanted not in touched_fps:
        return None
    expected = touched_fps[wanted]
    stored = all_detectors.get(wanted)
    if (
        fingerprints.get(wanted) == expected
        and isinstance(stored, dict)
        and _detector_fingerprint(stored) == expected
    ):
        return expected
    return None


def _stored_subtree_fingerprints_match(
    all_detectors: dict[str, Any], touched_fps: dict[str, str]
) -> bool:
    return all(
        isinstance(all_detectors.get(key), dict)
        and _detector_fingerprint(all_detectors[key]) == fp
        for key, fp in touched_fps.items()
    )


def _stored_fingerprint_entries_match(
    fingerprints: dict[str, Any], touched_fps: dict[str, str]
) -> bool:
    return all(fingerprints.get(key) == fp for key, fp in touched_fps.items())


def _untargeted_cache_unchanged(
    previous_fingerprint: str,
    touched_fps: dict[str, str],
    envelope: dict[str, Any],
    all_detectors: dict[str, Any],
    fingerprints: dict[str, Any],
) -> str | None:
    if (
        previous_fingerprint == _envelope_fingerprint(envelope)
        and _stored_subtree_fingerprints_match(all_detectors, touched_fps)
        and _stored_fingerprint_entries_match(fingerprints, touched_fps)
    ):
        return previous_fingerprint
    return None


def _unchanged_cache_fingerprint(
    wanted: str | None,
    previous_fingerprint: str,
    *,
    touched_fps: dict[str, str],
    envelope: dict[str, Any],
    all_detectors: dict[str, Any],
    fingerprints: dict[str, Any],
) -> str | None:
    if wanted is not None:
        return _targeted_cache_unchanged(
            wanted, touched_fps, all_detectors, fingerprints
        )
    if previous_fingerprint:
        return _untargeted_cache_unchanged(
            previous_fingerprint,
            touched_fps,
            envelope,
            all_detectors,
            fingerprints,
        )
    return None


def save_detector_cache(
    state_path: Path,
    detectors: Mapping[str, Any],
    *,
    previous_fingerprint: str = "",
    lang: str | None = None,
) -> str:
    """Merge *detectors* into ``cache.json``; return the fingerprint to pass back.

    Callers write it while holding the state lock (the scan merge does);
    the write stays atomic but skips the fsync (ARCHITECTURE §5 reserves
    durable writes for artifacts that cannot be regenerated). Touched
    languages are the explicit/stem language when given, else derived
    from the incoming slots. A targeted save writes only that language's
    subtree — other-language slots in the payload are ignored, so a
    stale copy loaded before a concurrent scan cannot revert the fresher
    subtree that scan wrote. A targeted skip requires both the stored
    fingerprints entry and the stored subtree hash to match. An untargeted
    skip requires the previous envelope fingerprint, every touched stored
    subtree hash, and the stored fingerprints entries to match. This
    re-hashes each stored subtree (and the whole envelope on untargeted
    saves) on unchanged saves. Untouched languages always survive a
    rewrite (read-modify-write), so a stale-fingerprint save for one
    language never drops another's subtree.
    """
    wanted, touched = _touched_languages(state_path, detectors, lang)
    if not touched:
        return previous_fingerprint
    path = detector_cache_path(state_path)
    envelope = _read_detector_envelope(path)
    all_detectors: dict[str, Any] = dict(envelope.get("detectors", {}))
    fingerprints: dict[str, Any] = dict(envelope.get("fingerprints", {}))
    touched_fps = {
        key: _detector_fingerprint(subtree) for key, subtree in touched.items()
    }
    skipped = _unchanged_cache_fingerprint(
        wanted,
        previous_fingerprint,
        touched_fps=touched_fps,
        envelope=envelope,
        all_detectors=all_detectors,
        fingerprints=fingerprints,
    )
    if skipped is not None:
        return skipped
    for key, subtree in touched.items():
        all_detectors[key] = subtree
        fingerprints[key] = touched_fps[key]
    payload = json.dumps(all_detectors, sort_keys=True, separators=(",", ":"), default=json_default)
    fps = json.dumps(fingerprints, sort_keys=True, separators=(",", ":"))
    content = '{"version": %d, "fingerprints": %s, "detectors": %s}\n' % (_DETECTOR_CACHE_FORMAT_VERSION, fps, payload)
    safe_write_text(path, content)
    if wanted is not None and wanted in touched_fps:
        return touched_fps[wanted]
    return _envelope_fingerprint(
        {"detectors": all_detectors, "fingerprints": fingerprints}
    )
