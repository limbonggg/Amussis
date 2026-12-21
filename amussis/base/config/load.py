"""Project config loading, corruption recovery and scope enforcement."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .migration import (
    _migrate_from_state_files as _migrate_from_state_files_impl,
)
from .migration import (
    _strip_embedded_config_from_state_files as _strip_embedded_impl,
)
from .operator import (
    MIGRATION_REFUSED_REMEDIES,
    OPERATOR_SCOPE_KEYS,
    clear_containment_warning_cache_for_tests,
    clear_removed_agent_steering_note_cache_for_tests,
    clear_zone_override_warning_cache_for_tests,
    drop_removed_agent_steering_keys,
    operator_scope_overrides,
)
from .paths import _default_config_file
from .schema import CONFIG_SCHEMA
from amussis.base.discovery.backup_rotation import (
    DOCUMENT_MAX_BYTES,
    DocumentTooLargeError,
    read_document_bytes,
    read_document_text,
)
from .settings import save_config
from .zone_scope import zone_overrides_empty
from amussis.base.discovery.file_paths import quarantine_copy
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS
from amussis.base.coercions import rename_key

logger = logging.getLogger(__name__)


_CORRUPT_CONFIG_WARNED: set[tuple[str, str, str | None]] = set()


def _bounded_sha256(path: Path) -> str:
    """Hash one document without materializing an oversize one.

    The hash and the size check read the same bytes through the bounded
    reader, so a file that grows between a stat and a read cannot slip past
    the cap.
    """
    try:
        data = read_document_bytes(path)
    except DocumentTooLargeError:
        return f"oversize:{path.stat().st_size}"
    return hashlib.sha256(data).hexdigest()


def _corrupt_config_cache_key(path: Path) -> tuple[str, str, str | None]:
    """Fingerprint the corruption evidence behind a failed load of *path*.

    Best-effort reads: a file that cannot be read fingerprints as ``""``,
    which still dedupes a persistently unreadable path, while bytes that
    change -- or a file that becomes readable again -- hash differently and
    re-warn.
    """
    resolved = str(path.resolve())
    try:
        primary = _bounded_sha256(path)
    except OSError:
        primary = ""
    backup = path.with_suffix(".json.bak")
    if not backup.exists():
        return (resolved, primary, None)
    try:
        return (resolved, primary, _bounded_sha256(backup))
    except OSError:
        return (resolved, primary, "")


def _load_config_json(path: Path) -> dict[str, Any]:
    payload = json.loads(read_document_text(path))
    if not isinstance(payload, dict):
        raise ValueError("config file root must be a JSON object")
    return payload


def _load_config_payload(
    path: Path,
    *,
    strip_config_fn: Callable[[Path], None] | None = None,
    read_only: bool = False,
) -> dict[str, Any]:
    if read_only:
        strip_config_fn = None
    if path.exists():
        try:
            payload = _load_config_json(path)
        except JSON_PARSE_EXCEPTIONS as ex:
            warned = _corrupt_config_cache_key(path)
            emit = warned not in _CORRUPT_CONFIG_WARNED
            if emit:
                _CORRUPT_CONFIG_WARNED.add(warned)
            backup = path.with_suffix(".json.bak")
            if backup.exists():
                if emit:
                    logger.warning(
                        "Primary config load failed for %s; attempting backup %s: %s",
                        path,
                        backup,
                        ex,
                    )
                try:
                    backup_payload = _load_config_json(backup)
                    if emit:
                        logger.warning(
                            "Recovered config from backup %s after primary load failure at %s",
                            backup,
                            path,
                        )
                        print(
                            f"  ⚠ Config file corrupted ({ex}), loaded from backup.",
                            file=sys.stderr,
                        )
                    return backup_payload
                except JSON_PARSE_EXCEPTIONS as backup_ex:
                    if emit:
                        logger.warning(
                            "Backup config load failed from %s after corruption in %s: %s",
                            backup,
                            path,
                            backup_ex,
                        )
                        logger.debug(
                            "Backup config load failed from %s: %s",
                            backup,
                            backup_ex,
                        )
            if emit:
                logger.warning(
                    "Config file load failed for %s and backup recovery was unavailable. "
                    "Falling back to defaults: %s",
                    path,
                    ex,
                )
                print(f"  ⚠ Config file corrupted ({ex}). Using defaults.", file=sys.stderr)
            if not read_only and isinstance(ex, DocumentTooLargeError):
                # The cap refused the bytes; copying them aside would read
                # the same oversize file whole. Leave it in place instead.
                logger.warning(
                    "Config file %s exceeds the %s-byte read cap;"
                    " not preserving a quarantine copy",
                    path,
                    DOCUMENT_MAX_BYTES,
                )
            elif not read_only:
                try:
                    preserved = quarantine_copy(path)
                    logger.debug("Preserved corrupted config bytes at %s", preserved)
                except OSError as quarantine_ex:
                    logger.debug(
                        "Failed to preserve corrupted config file %s: %s",
                        path,
                        quarantine_ex,
                    )
            return {}
        else:
            if strip_config_fn is not None:
                _strip_embedded_impl(path, strip_config_fn)
            return payload
    if read_only:
        # In-memory migration only: a read-only caller must not create
        # config.json or strip the embedded blocks it reads.
        return _migrate_from_state_files_impl(
            path, save_config_fn=None, strip_config_fn=None
        )
    return _migrate_from_state_files(path, strip_config_fn=strip_config_fn)


def _migrate_legacy_noise_keys(config: dict[str, Any]) -> None:
    """Rename retired key spellings in the loaded dict, in memory only.

    The rename is honored by every reader of the returned dict; it reaches
    disk when the operator next writes deliberately, never on a load.
    """
    for old, new in (
        ("finding_noise_budget", "issue_noise_budget"),
        ("finding_noise_global_budget", "issue_noise_global_budget"),
    ):
        rename_key(config, old, new)


def _fill_project_scoped_defaults(config: dict[str, Any]) -> None:
    """Fill absent project-scoped keys with their schema defaults, in memory.

    Holding a complete dict is how the rest of the tool consumes config, but a
    filled key is a *representation* of an absent key: it is not a change to
    the file. ``load_config`` used to treat this fill as a reason to rewrite
    ``<repo>/.amussis/config.json`` and rotate its ``.bak``, which mutated a
    tree the tool is only supposed to read on every command -- including
    ``config migrate --operator-scope``'s dry run. Nothing in a load rewrites
    the file: the rename in :func:`_migrate_legacy_noise_keys` is honored in
    the returned dict and reaches disk with the next explicit write.

    ``badge_path`` needs no normalization here: it is operator-scoped, so the
    loop skips it and the effective value comes from operator scope or the
    schema default.
    """
    for key, schema in CONFIG_SCHEMA.items():
        if key in OPERATOR_SCOPE_KEYS:
            continue
        if key not in config:
            config[key] = copy.deepcopy(schema.default)


_OPERATOR_SCOPE_WARNED: set[tuple[str, tuple[str, ...]]] = set()


def clear_operator_scope_warning_cache_for_tests() -> None:
    """Reset the operator-scope warning de-duplication state.

    The cache needs no reset to be order-safe -- it keys on a resolved path and
    every test gets its own ``tmp_path``, exactly like ``_CONTAINMENT_WARNED`` --
    but a pin that asserts on firing *counts* has to own its own state, so it
    does not pass by accident and break when an earlier test happens to reuse a
    path. Same shape as ``clear_coverage_read_warning_cache_for_tests``.

    The malformed ``zone_overrides`` warning is a second, narrower cache in
    ``operator.py`` (it reports storage repair, not repository scope), the
    corrupt-config warning is a third (:data:`_CORRUPT_CONFIG_WARNED`), and the
    in-tree operator-config containment warning is a fourth
    (:data:`operator._CONTAINMENT_WARNED`); all are reset here so a test that
    counts warnings owns all of the state.
    """
    _OPERATOR_SCOPE_WARNED.clear()
    clear_containment_warning_cache_for_tests()
    clear_removed_agent_steering_note_cache_for_tests()
    clear_zone_override_warning_cache_for_tests()
    clear_corrupt_config_warning_cache_for_tests()


def clear_corrupt_config_warning_cache_for_tests() -> None:
    """Reset the corrupt-config warning de-duplication state.

    Same shape as :func:`clear_operator_scope_warning_cache_for_tests`: the
    cache keys on a resolved path, so ``tmp_path`` already isolates it per
    test, but a pin that asserts on firing *counts* has to own its own state.
    Also reset by ``clear_operator_scope_warning_cache_for_tests``, so the
    warning-count pins need no new fixture.
    """
    _CORRUPT_CONFIG_WARNED.clear()


def _operator_scope_setting_keys(payload: dict[str, Any]) -> list[str]:
    """Operator-scoped keys *payload* sets to something other than its default.

    Presence alone is not news. ``load_config`` used to persist schema
    defaults into the project file, so every project scanned by an older build
    carries ``ignore: []``, ``ignore_metadata: {}`` and ``zone_overrides: {}``
    next to any real setting. A value equal to the schema default cannot change
    behaviour -- it is what the repository would get with no key at all -- so
    reporting it would make an upgrade look like a scoring attack and would
    advertise gated commands for values that are already the default.

    Enforcement does not use this predicate: every present operator key is still
    replaced by operator scope or the schema default in ``load_config``. Only
    the *reports* (the load warning and ``migrate_operator_scope``) filter, so
    the operator reads news, not upgrade noise.

    ``zone_overrides`` cannot be compared to its schema default with ``!=``
    once the version-2 envelope exists: ``{"version": 2, "projects": {},
    "global": {}}`` is an empty setting with a different spelling, and every
    explicit write normalises to it. :func:`zone_overrides_empty` is the
    shape-aware predicate, so the empty envelope neither warns nor counts as a
    lever.
    """
    keys: list[str] = []
    for key in OPERATOR_SCOPE_KEYS:
        if key not in payload:
            continue
        if key == "zone_overrides":
            if not zone_overrides_empty(payload[key]):
                keys.append(key)
            continue
        if payload[key] != CONFIG_SCHEMA[key].default:
            keys.append(key)
    return sorted(keys)


def _ignore_operator_scope_keys(config: dict[str, Any], path: Path) -> list[str]:
    """Report operator-scoped keys that came from the scanned repository.

    This is the enforcement point for the scope split: a value in
    ``<repo>/.amussis/config.json`` for any key in ``OPERATOR_SCOPE_KEYS``
    must not be honoured. The *caller* builds the effective config; this
    function must never mutate the on-disk file. Silently editing the tree
    being scanned is its own problem, and it also erases the record the
    operator needs: ``config migrate --operator-scope`` refuses every one of
    these keys and reports what the repository tried, so deleting a key
    here would hide the attempt rather than move it.

    Returns the ignored key names. Enforcement does not depend on the caller
    consuming them: ``load_config`` replaces every operator-scoped value in the
    config it returns with operator scope or the schema default, and it keeps the
    repository's copies on disk on purpose, as the record of the attempt -- a
    load never writes the project file.

    "Ignored" here means a value that could change behaviour: a repo copy equal
    to the schema default is not reported (see
    :func:`_operator_scope_setting_keys`), because older builds wrote those
    defaults into every project file and they decide nothing.

    Only the *warning* is emitted once per ``(path, key set)`` -- see
    :data:`_OPERATOR_SCOPE_WARNED`. ``load_config`` runs a dozen times per scan,
    and eleven copies of a paragraph that names every gated route is not
    information, it is noise that trains the operator to stop reading warnings.
    The enforcement itself is unconditional and per call.
    """
    present = _operator_scope_setting_keys(config)
    if not present:
        return []
    warned = (str(path.resolve()), tuple(present))
    if warned in _OPERATOR_SCOPE_WARNED:
        return present
    _OPERATOR_SCOPE_WARNED.add(warned)
    routes: dict[str, list[str]] = {}
    for key in present:
        routes.setdefault(MIGRATION_REFUSED_REMEDIES[key], []).append(key)
    logger.warning(
        "Ignoring operator-scoped setting(s) %s in %s. These decide what the "
        "tool does, so a copy that ships with the scanned repository carries "
        "no authority -- the repository cannot set them -- and "
        "`amussis config migrate --operator-scope` will not move them "
        "either: a bulk copy of a file the scan target owns is not a "
        "deliberate grant. Set each one yourself, on its gated route: %s.",
        ", ".join(present),
        path,
        "; ".join(f"{route} ({', '.join(keys)})" for route, keys in routes.items()),
    )
    return present


def load_config(
    path: Path | None = None,
    *,
    strip_config_fn: Callable[[Path], None] | None = None,
    read_only: bool = False,
) -> dict[str, Any]:
    """Load config from disk, auto-migrating from state files if needed.

    A load never writes an existing project file: missing keys are filled
    with defaults in the dict it returns, a retired key spelling is renamed
    in that dict, and an unparseable file falls back to a readable backup
    (or defaults), its bytes left in place -- a ``.corrupted`` copy is made
    only when no backup rescues the load.
    The rename reaches disk with the next explicit write, which saves this
    same renamed view. If no config.json exists, attempts migration from
    state-*.json files, which does create it. *strip_config_fn*, when
    supplied, removes the migrated embedded ``config`` blocks from the
    state files through the caller's locked state door; the app layer
    supplies it at command setup.  A strip-enabled load also removes
    blocks a previous plain load left behind when it created
    ``config.json``; without a strip function the blocks stay put
    (never an unlocked rewrite from this layer).

    Operator-scoped keys are never sourced from *path*: they come from the
    operator config (see :mod:`amussis.base.config.operator`), which the scan
    target cannot write.

    *read_only* suppresses every write a load can make: a missing
    ``config.json`` is migrated from the state files in memory only, an
    embedded ``config`` block is left in place, and a corrupt file is not
    copied aside. The returned dict is the same either way.
    """
    p = path or _default_config_file()
    config = _load_config_payload(
        p, strip_config_fn=strip_config_fn, read_only=read_only
    )
    _ignored = _ignore_operator_scope_keys(config, p)

    drop_removed_agent_steering_keys(config, source=str(p.resolve()))
    _migrate_legacy_noise_keys(config)
    _fill_project_scoped_defaults(config)

    overrides = operator_scope_overrides()
    for key in OPERATOR_SCOPE_KEYS:
        if key in overrides:
            config[key] = overrides[key]
        else:
            config[key] = copy.deepcopy(CONFIG_SCHEMA[key].default)
    return config


def config_for_query(config: dict[str, Any]) -> dict[str, Any]:
    """Return a sanitized config dict suitable for query.json.

    ``query.json`` is written to ``<project>/.amussis/query.json`` -- inside
    the tree being scanned, so it is readable by the repository, by whoever
    picks up the CI artifact, and by anyone the repo is shared with. It is
    therefore a **public** projection: project-scope keys only.

    Operator-scope keys are dropped, not defaulted. ``trusted_plugins`` alone
    carries the absolute path and sha256 of every plugin the operator ever
    approved, on every project -- publishing that discloses their home
    directory layout and hands an attacker the exact paths to target. Emitting
    the schema default instead would keep the shape but state something false
    about the operator's machine, so the keys are simply absent.
    """
    return {
        key: config.get(key, schema.default)
        for key, schema in CONFIG_SCHEMA.items()
        if key not in OPERATOR_SCOPE_KEYS
    }


def _migrate_from_state_files(
    config_path: Path,
    *,
    strip_config_fn: Callable[[Path], None] | None = None,
) -> dict:
    """Compatibility wrapper for state-file config migration."""
    return _migrate_from_state_files_impl(
        config_path, save_config_fn=save_config, strip_config_fn=strip_config_fn
    )


__all__ = [
    "_ignore_operator_scope_keys",
    "_load_config_json",
    "_load_config_payload",
    "_migrate_from_state_files",
    "_operator_scope_setting_keys",
    "clear_corrupt_config_warning_cache_for_tests",
    "clear_operator_scope_warning_cache_for_tests",
    "config_for_query",
    "load_config",
]
