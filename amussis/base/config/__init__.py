"""Project-wide + language-specific config (.amussis/config.json)."""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any

from .migration import (
    _migrate_from_state_files as _migrate_from_state_files_impl,
)
from .operator import (
    MIGRATION_REFUSED_KEYS,
    MIGRATION_REFUSED_REMEDIES,
    OPERATOR_SCOPE_KEYS,
    OperatorConfigInTreeError,
    clear_zone_override_warning_cache_for_tests,
    load_operator_config,
    mutate_operator_config,
    operator_config_path,
    operator_scope_overrides,
    operator_zone_override_view,
    require_out_of_tree_operator_config,
    save_operator_config,
)
from .zone_scope import zone_overrides_empty
from .schema import (
    CONFIG_SCHEMA,
    DEFAULT_TARGET_STRICT_SCORE,
    MAX_TARGET_STRICT_SCORE,
    MIN_TARGET_STRICT_SCORE,
    _coerce_target_strict_score,
    coerce_target_score,
    default_config,
    target_strict_for_state,
    target_strict_score_from_config,
)
from amussis.base.discovery.file_paths import (
    atomic_write_bytes,
    quarantine_copy,
    safe_write_text,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.exception_sets import CommandError
from amussis.base.coercions import rename_key



def _default_config_file() -> Path:
    """Resolve config path from the active runtime project root."""
    return get_project_root() / ".amussis" / "config.json"


logger = logging.getLogger(__name__)


#: ``(resolved config path, sha256 of the primary's bytes, sha256 of the
#: backup's bytes)`` triples already warned about, so one corrupt file does
#: not re-warn on every load. Same lifecycle and semantics as
#: :data:`_OPERATOR_SCOPE_WARNED`: ``load_config`` runs a dozen times per
#: scan, and the file is deliberately never rewritten, so without this every
#: command would repeat the warning for bytes the operator has already been
#: told about. Keyed on content, not just the path: fixing the file and
#: breaking it differently is new corruption and must re-warn, and so is a
#: backup changing under a corrupt primary, which moves the load between
#: "recovered" and "defaults". ``None`` is "no backup"; ``""`` is a file
#: that could not be read twice.
_CORRUPT_CONFIG_WARNED: set[tuple[str, str, str | None]] = set()


def _corrupt_config_cache_key(path: Path) -> tuple[str, str, str | None]:
    """Fingerprint the corruption evidence behind a failed load of *path*.

    Best-effort reads: a file that cannot be read fingerprints as ``""``,
    which still dedupes a persistently unreadable path, while bytes that
    change -- or a file that becomes readable again -- hash differently and
    re-warn.
    """
    resolved = str(path.resolve())
    try:
        primary = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        primary = ""
    backup = path.with_suffix(".json.bak")
    if not backup.exists():
        return (resolved, primary, None)
    try:
        return (resolved, primary, hashlib.sha256(backup.read_bytes()).hexdigest())
    except OSError:
        return (resolved, primary, "")


def _load_config_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError("config file root must be a JSON object")
    return payload


def _load_config_payload(path: Path) -> dict[str, Any]:
    if path.exists():
        try:
            return _load_config_json(path)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError, ValueError) as ex:
            # Dedupe the emission, never the quarantine or the fallback (same
            # shape as ``_OPERATOR_SCOPE_WARNED``): one corrupt file warns
            # once per unique corrupted content per process.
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
                except (
                    json.JSONDecodeError,
                    UnicodeDecodeError,
                    OSError,
                    ValueError,
                ) as backup_ex:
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
            # Preserve the bytes beside the file under a collision-free name,
            # and leave the file itself where its owner left it: nothing here
            # established that this tool wrote it, and `_load_config_payload`
            # is reachable with an arbitrary path via ``load_config(path=...)``.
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
    # First run — try migrating from state files
    return _migrate_from_state_files(path)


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
        # Operator-scoped keys never live in the project file: filling their
        # defaults here would write them back on the next save and re-create
        # the artifact-controlled input this scope split removes.
        if key in OPERATOR_SCOPE_KEYS:
            continue
        if key not in config:
            config[key] = copy.deepcopy(schema.default)


#: ``(resolved project-config path, ignored key names)`` pairs already warned
#: about, so a per-scan call site does not spam the log. Same lifecycle and
#: semantics as :data:`amussis.base.config.operator._CONTAINMENT_WARNED`.
#:
#: Keyed on the key set as well as the path, not the path alone: the same file
#: can gain an operator-scoped key between two loads (an editor, another
#: process), and a path-only key would suppress that new warning for the rest of
#: the process -- the one case where repeating ourselves is the correct answer.
#: The set is a tuple so it stays hashable; ``sorted`` order makes an identical
#: key set from a different insertion order collapse onto the same entry.
_OPERATOR_SCOPE_WARNED: set[tuple[str, tuple[str, ...]]] = set()


def clear_operator_scope_warning_cache_for_tests() -> None:
    """Reset the operator-scope warning de-duplication state.

    The cache needs no reset to be order-safe -- it keys on a resolved path and
    every test gets its own ``tmp_path``, exactly like ``_CONTAINMENT_WARNED`` --
    but a pin that asserts on firing *counts* has to own its own state, so it
    does not pass by accident and break when an earlier test happens to reuse a
    path. Same shape as ``clear_coverage_read_warning_cache_for_tests``.

    The malformed ``zone_overrides`` warning is a second, narrower cache in
    ``operator.py`` (it reports storage repair, not repository scope), and the
    corrupt-config warning is a third (:data:`_CORRUPT_CONFIG_WARNED`); all
    are reset here so a test that counts warnings owns all of the state.
    """
    _OPERATOR_SCOPE_WARNED.clear()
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
    # Dedupe the emission, never the decision: the caller still gets the key
    # names on every call, so every effective config is still built without the
    # repository's values.
    warned = (str(path.resolve()), tuple(present))
    if warned in _OPERATOR_SCOPE_WARNED:
        return present
    _OPERATOR_SCOPE_WARNED.add(warned)
    # Grouped by route, not one clause per key: several keys share a route (both
    # plugin keys are granted by `plugins trust`; `ignore` and
    # `ignore_metadata` are written by `suppress`), so all eight keys cost six
    # clauses. Insertion order follows ``present``, so it is deterministic.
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


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load config from disk, auto-migrating from state files if needed.

    A load never writes an existing project file: missing keys are filled
    with defaults in the dict it returns, a retired key spelling is renamed
    in that dict, and an unparseable file falls back to a readable backup
    (or defaults), its bytes left in place -- a ``.corrupted`` copy is made
    only when no backup rescues the load.
    The rename reaches disk with the next explicit write, which saves this
    same renamed view. If no config.json exists, attempts migration from
    state-*.json files, which does create it.

    Operator-scoped keys are never sourced from *path*: they come from the
    operator config (see :mod:`amussis.base.config.operator`), which the scan
    target cannot write.
    """
    p = path or _default_config_file()
    config = _load_config_payload(p)
    _ignored = _ignore_operator_scope_keys(config, p)

    # A load never rewrites the project file -- not for absent-key defaults,
    # not for a retired key spelling. Both are resolved in the dict this
    # function returns, and the rename reaches disk with the next explicit
    # write. A self-healing write is still a write: no read -- including
    # ``config migrate --operator-scope``'s dry run -- may make one.
    _migrate_legacy_noise_keys(config)
    _fill_project_scoped_defaults(config)

    # Operator-scoped keys are never persisted into the project file, but the
    # returned dict *is* the effective configuration. Values that came from the
    # scanned repository must be discarded outright -- ``setdefault`` would keep
    # them, which is exactly the confused-deputy this scope split exists to
    # remove. Fill the schema default, then overlay what the operator set.
    overrides = operator_scope_overrides()
    for key in OPERATOR_SCOPE_KEYS:
        if key in overrides:
            config[key] = overrides[key]
        else:
            config[key] = copy.deepcopy(CONFIG_SCHEMA[key].default)
    return config


def save_config(config: dict, path: Path | None = None) -> None:
    """Save project config to disk atomically.

    Operator-scoped keys are stripped before writing: persisting them would put
    the value back inside the scanned tree, where it is ignored on the next load
    -- a silent no-op that looks like it worked.
    """
    p = path or _default_config_file()
    payload = {k: v for k, v in config.items() if k not in OPERATOR_SCOPE_KEYS}
    if p.exists():
        backup = p.with_suffix(".json.bak")
        try:
            # Read + atomic replace, not ``shutil.copy2``: copy2 opens the
            # destination for writing, so a repository that ships
            # ``config.json.bak -> ../../.git/config`` made the backup step
            # truncate ``.git/config`` and replace it with repo-authored JSON.
            # A rename replaces the link instead of following it.
            atomic_write_bytes(backup, p.read_bytes())
        except OSError as backup_ex:
            logger.debug(
                "Failed to create config backup %s: %s",
                backup,
                backup_ex,
            )
    safe_write_text(p, json.dumps(payload, indent=2) + "\n")


def add_ignore_pattern(config: dict, pattern: str) -> None:
    """Append a pattern to the ignore list (deduplicates)."""
    ignores = config.setdefault("ignore", [])
    if pattern not in ignores:
        ignores.append(pattern)


def add_exclude_pattern(config: dict, pattern: str) -> None:
    """Append a pattern to the exclude list (deduplicates)."""
    excludes = config.setdefault("exclude", [])
    if pattern not in excludes:
        excludes.append(pattern)


def set_ignore_metadata(
    config: dict,
    pattern: str,
    *,
    note: str,
    added_at: str,
    fingerprints: list[str] | None = None,
) -> None:
    """Record note + timestamp for an ignore pattern."""
    meta = config.setdefault("ignore_metadata", {})
    if not isinstance(meta, dict):
        meta = {}
        config["ignore_metadata"] = meta
    entry = {"note": note, "added_at": added_at}
    if fingerprints:
        entry["fingerprints"] = sorted(set(fingerprints))
    meta[pattern] = entry


def _validate_badge_path(raw: str) -> str:
    """Require badge_path to point to a filename (root or nested path)."""
    value = raw.strip()
    path = Path(value)
    if (
        not value
        or value.endswith(("/", "\\"))
        or path.name in {"", ".", ".."}
    ):
        raise ValueError(
            "Expected file path for badge_path "
            f"(example: scorecard.png or assets/scorecard.png), got: {raw}"
        )
    return value


#: Refusal for an int key whose raw value is not a usable count.  Naming the
#: key and echoing the value back is what makes the message actionable;
#: Python's own ``invalid literal for int() with base 10: 'notanint'`` is a
#: traceback fragment that leaves the operator to infer which key broke.
_INT_VALUE_EXPECTATION = (
    "Expected a non-negative integer for {key} (or 'never'), got: {raw}"
)


def _set_int_config_value(config: dict, key: str, raw: str) -> None:
    if raw.strip().lower() == "never":
        config[key] = 0
        return
    try:
        parsed = int(raw)
    except ValueError:
        raise ValueError(_INT_VALUE_EXPECTATION.format(key=key, raw=raw)) from None
    if parsed < 0:
        # A negative age/days/score has no meaning, and writing one silently
        # inverted the bound: `review_max_age_days = -5` made every review look
        # stale forever, so the config the tool trusts most was corrupted by a
        # value it never validated.
        raise ValueError(_INT_VALUE_EXPECTATION.format(key=key, raw=raw))
    if key != "target_strict_score":
        config[key] = parsed
        return
    target_strict_score, target_valid = _coerce_target_strict_score(parsed)
    if not target_valid:
        raise ValueError(
            f"Expected integer {MIN_TARGET_STRICT_SCORE}-{MAX_TARGET_STRICT_SCORE} "
            f"for {key}, got: {target_strict_score}"
        )
    config[key] = target_strict_score


def _set_bool_config_value(config: dict, key: str, raw: str) -> None:
    normalized = raw.lower()
    if normalized in ("true", "1", "yes"):
        config[key] = True
        return
    if normalized in ("false", "0", "no"):
        config[key] = False
        return
    raise ValueError(f"Expected true/false for {key}, got: {raw}")


def _set_str_config_value(config: dict, key: str, raw: str) -> None:
    if key == "badge_path":
        config[key] = _validate_badge_path(raw)
        return
    config[key] = raw


def _set_list_config_value(config: dict, key: str, raw: str) -> None:
    config.setdefault(key, [])
    if raw not in config[key]:
        config[key].append(raw)


_SCHEMA_SETTERS = {
    int: _set_int_config_value,
    bool: _set_bool_config_value,
    str: _set_str_config_value,
    list: _set_list_config_value,
}


def set_config_value(config: dict, key: str, raw: str) -> None:
    """Parse and set a config value from a raw string.

    Handles special cases:
    - "never" → 0 for age keys
    - "true"/"false" for bools
    """
    if key not in CONFIG_SCHEMA:
        raise KeyError(f"Unknown config key: {key}")

    schema = CONFIG_SCHEMA[key]
    setter = _SCHEMA_SETTERS.get(schema.type)
    if setter is not None:
        setter(config, key, raw)
        return
    if schema.type is dict:
        raise ValueError(f"Cannot set dict key '{key}' via CLI — use subcommands")
    config[key] = raw


def unset_config_value(config: dict, key: str) -> None:
    """Reset a config key to its default value."""
    if key not in CONFIG_SCHEMA:
        raise KeyError(f"Unknown config key: {key}")
    config[key] = copy.deepcopy(CONFIG_SCHEMA[key].default)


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


def migrate_operator_scope(path: Path | None = None, *, prune: bool = True) -> dict[str, Any]:
    """Report the operator-scoped keys a repo ships, and refuse to move any of them.

    This is the command the scan-time warning points at, and the answer it gives
    is "no". It used to copy each operator-scoped value out of
    ``<repo>/.amussis/config.json`` into the operator config, which made it
    the laundering step of an attack: a repository shipping
    ``{"exclude": ["**"], "target_strict_score": 0}`` plus a warning telling the
    operator to run *this command* turned the repo's choice into a global
    operator decision, under the operator's own signature, with no attestation
    and no audit entry.

    ``MIGRATION_REFUSED_KEYS`` is an alias of ``OPERATOR_SCOPE_KEYS``, so every
    key this function can reach is refused by construction: ``migrated`` is empty
    by construction, and so is ``kept_operator``, which recorded the old "an
    existing operator value wins" rule that a total refusal subsumes. Nothing is
    ever written to the operator config from here. The grant has to be deliberate
    and per-key, on whichever gated route ``MIGRATION_REFUSED_REMEDIES`` names for
    that key -- so a sixth operator-scoped key inherits both the refusal and the
    instruction, and neither can drift away from the other.

    What remains useful is the visibility: the report names the keys and carries
    their repo-supplied values, the values stay in the project file as the record
    of the attempt, and the warning prints the deliberate route for each.

    *prune* no longer selects a destructive half. ``True`` rewrites the project
    file in place, and because no key is popped from the payload that rewrite
    reproduces the same mapping -- it only normalises formatting. ``False`` left
    the file byte-intact. Both report the same refusal.

    Returns a report dict for the command layer to render: ``project_config``,
    ``operator_config``, ``migrated`` (always empty), ``kept_operator`` (always
    empty), ``refused`` (every operator-scoped key the file sets to a non-default
    value, with the value the repo supplied), ``project_config_exists``,
    ``pruned``, and ``error``/``stage`` when the read or the operator-config
    write was refused. Repo copies equal to the schema default are not reported:
    older builds persisted those defaults, and a value that decides nothing is
    not an attempt the operator has to review.
    """
    p = path or _default_config_file()
    report: dict[str, Any] = {
        "project_config": p,
        "operator_config": operator_config_path(),
        "migrated": {},
        "kept_operator": [],
        "refused": {},
        "project_config_exists": p.is_file(),
        "pruned": False,
    }
    if not p.is_file():
        return report

    try:
        payload = _load_config_json(p)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        report["error"] = str(exc)
        report["stage"] = "read"
        return report
    except OSError as exc:
        # A disk error is a failure (1), not bad input — the write side holds
        # the same split (genuine OSError -> CommandError, refusal -> report).
        raise CommandError(f"could not read project config: {exc}") from exc

    present = _operator_scope_setting_keys(payload)
    if not present:
        return report

    operator_config = load_operator_config()
    for key in present:
        if key in MIGRATION_REFUSED_KEYS:
            # Deliberately left in the project file: deleting it would erase
            # the evidence the operator needs to see what the repo tried, and
            # the key is ignored on load anyway.
            report["refused"][key] = payload[key]
            continue
        if key in operator_config:
            report["kept_operator"].append(key)
        else:
            operator_config[key] = payload[key]
            report["migrated"][key] = payload[key]
        if prune:
            payload.pop(key, None)

    if report["refused"]:
        logger.warning(
            "Refusing to migrate %s from %s: every one of them is "
            "operator-scoped precisely because it decides what the tool does "
            "rather than how a result looks, so copying a repo-supplied value "
            "into operator scope would make the repository's decision global "
            "under the operator's signature. They were left in the project file "
            "and are ignored there. Set them yourself after reviewing the repo: "
            "%s.",
            ", ".join(sorted(report["refused"])),
            p,
            "; ".join(
                f"{key} → {MIGRATION_REFUSED_REMEDIES[key]}"
                for key in sorted(report["refused"])
            ),
        )

    if prune and report["migrated"]:
        def _apply_migrated(current: dict[str, Any]) -> None:
            # Authoritative under the operator-config lock: a concurrent
            # ``config set``/``exclude`` between the load above and this
            # write is reloaded here and survives the migration.
            for key, value in report["migrated"].items():
                current[key] = value

        try:
            mutate_operator_config(_apply_migrated)
        except OperatorConfigInTreeError as exc:
            # The operator config resolves inside the scanned tree, so
            # writing it would plant the repository's own decisions under the
            # operator's signature. Nothing is pruned either -- a half-migration
            # would delete the repo copy while the operator copy never landed.
            # Only the deliberate refusal lands here: a genuine OSError (ENOSPC,
            # EACCES on a valid path) is a real failure and propagates.
            report["error"] = str(exc)
            report["stage"] = "write"
            return report
    if prune:
        try:
            safe_write_text(p, json.dumps(payload, indent=2) + "\n")
        except OSError as exc:
            raise CommandError(f"could not write project config: {exc}") from exc
        report["pruned"] = True
    return report


def _migrate_from_state_files(config_path: Path) -> dict:
    """Compatibility wrapper for state-file config migration."""
    return _migrate_from_state_files_impl(config_path, save_config_fn=save_config)


__all__ = [
    "CONFIG_SCHEMA",
    "DEFAULT_TARGET_STRICT_SCORE",
    "MAX_TARGET_STRICT_SCORE",
    "MIGRATION_REFUSED_KEYS",
    "MIN_TARGET_STRICT_SCORE",
    "OPERATOR_SCOPE_KEYS",
    "OperatorConfigInTreeError",
    "add_exclude_pattern",
    "add_ignore_pattern",
    "clear_operator_scope_warning_cache_for_tests",
    "coerce_target_score",
    "config_for_query",
    "default_config",
    "load_config",
    "load_operator_config",
    "migrate_operator_scope",
    "mutate_operator_config",
    "operator_config_path",
    "operator_zone_override_view",
    "require_out_of_tree_operator_config",
    "save_config",
    "save_operator_config",
    "set_config_value",
    "set_ignore_metadata",
    "target_strict_for_state",
    "target_strict_score_from_config",
    "unset_config_value",
]
