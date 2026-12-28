"""Operator-scope migration reporting (``config migrate --operator-scope``)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .load import _load_config_json, _operator_scope_setting_keys
from .operator import (
    MIGRATION_REFUSED_KEYS,
    MIGRATION_REFUSED_REMEDIES,
    OperatorConfigInTreeError,
    load_operator_config,
    mutate_operator_config,
    operator_config_path,
)
from .paths import _default_config_file
from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS, CommandError

logger = logging.getLogger(__name__)


def _record_scope_entries(
    present: list[str],
    payload: dict[str, Any],
    operator_config: dict[str, Any],
    report: dict[str, Any],
    *,
    prune: bool,
) -> None:
    for key in present:
        if key in MIGRATION_REFUSED_KEYS:
            report["refused"][key] = payload[key]
            continue
        if key in operator_config:
            report["kept_operator"].append(key)
        else:
            operator_config[key] = payload[key]
            report["migrated"][key] = payload[key]
        if prune:
            payload.pop(key, None)


def _log_migration_refusals(report: dict[str, Any], p: Path) -> None:
    if not report["refused"]:
        return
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


def _apply_migrated_operator_values(report: dict[str, Any]) -> dict[str, Any] | None:
    def _apply_migrated(current: dict[str, Any]) -> None:
        for key, value in report["migrated"].items():
            current[key] = value

    try:
        mutate_operator_config(_apply_migrated)
    except OperatorConfigInTreeError as exc:
        report["error"] = str(exc)
        report["stage"] = "write"
        return report
    return None


def _write_pruned_project_config(p: Path, payload: dict[str, Any]) -> None:
    try:
        safe_write_text(p, json.dumps(payload, indent=2) + "\n")
    except OSError as exc:
        raise CommandError(f"could not write project config: {exc}") from exc


def _finalize_migration_report(
    report: dict[str, Any],
    payload: dict[str, Any],
    p: Path,
    *,
    prune: bool,
) -> dict[str, Any]:
    if prune and report["migrated"]:
        error_report = _apply_migrated_operator_values(report)
        if error_report is not None:
            return error_report
    if prune:
        _write_pruned_project_config(p, payload)
        report["pruned"] = True
    return report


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
    except OSError as exc:
        raise CommandError(f"could not read project config: {exc}") from exc
    except JSON_PARSE_EXCEPTIONS as exc:
        report["error"] = str(exc)
        report["stage"] = "read"
        return report

    present = _operator_scope_setting_keys(payload)
    if not present:
        return report

    operator_config = load_operator_config()
    _record_scope_entries(present, payload, operator_config, report, prune=prune)
    _log_migration_refusals(report, p)
    return _finalize_migration_report(report, payload, p, prune=prune)


__all__ = ["migrate_operator_scope"]
