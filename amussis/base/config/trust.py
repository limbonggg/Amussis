"""Plugin execution trust decisions.

A "user plugin" is a ``.py`` file inside ``<scanned-repo>/.amussis/plugins/``
that amussis imports with ``exec_module()``. That is arbitrary code execution
triggered by opening a repository, so the *only* acceptable answer to "should I
run this?" is one the operator gave, out of band, before the scan.

This module answers that question and nothing else. It never looks at the
scanned repository's config for permission -- see
:mod:`amussis.base.config.operator` for why.

Ways to be allowed, all operator-side:

1. ``AMUSSIS_TRUST_PLUGINS=1`` in the environment.
2. ``--trust-plugins`` on the command line (this process only).
3. ``trust_plugins: true`` in the **operator** config file.
4. The exact file is pinned by path **and** sha256, via
   ``amussis plugins trust <path>``.

All four are operator-side, and 3 and 4 additionally require the operator config
to live *outside* the scanned tree. A ``AMUSSIS_OPERATOR_CONFIG`` that points
inside the tree is writable by whoever wrote the repository, so it carries the
repository's decisions and may not authorise execution; preferences from
it still apply.

Approval is per file and hash-pinned on purpose. Trusting a *directory* would
mean "whatever bytes are here later", and the repository controls what bytes are
there: approve today's helper, and a later commit swaps in something else that
inherits the approval. Pinning the digest makes the approved artefact the only
thing that runs; a changed file is refused as ``hash_mismatch`` and the operator
is told to re-approve.

Permission is decided on the **resolved** path, so a symlink inside the scanned
tree cannot redirect execution to a file the operator never approved.
"""

from __future__ import annotations

import hashlib
import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.config.operator import (
    load_operator_config,
    mutate_operator_config,
    operator_config_in_project,
    operator_config_path,
)

logger = logging.getLogger(__name__)

TRUST_ALL_ENV = "AMUSSIS_TRUST_PLUGINS"

TRUSTED_PLUGINS_KEY = "trusted_plugins"

_RUNTIME_TRUST_ALL = False

__all__ = [
    "TRUST_ALL_ENV",
    "TRUSTED_PLUGINS_KEY",
    "TrustDecision",
    "describe_trusted_plugins",
    "plugin_digest",
    "plugin_trust_decision",
    "reset_runtime_trust",
    "set_runtime_trust_all",
    "trust_all_enabled",
    "trust_plugin_path",
    "trusted_plugin_pins",
    "untrust_plugin_path",
]


@dataclass(frozen=True)
class TrustDecision:
    """The answer to "may this plugin path be executed?".

    ``reason`` is a stable machine token so callers (and tests) can assert the
    *why* without matching prose. ``message`` is what a human reads.
    ``resolved`` names the approved path; ``source`` holds the exact bytes
    hashed for the decision, and the loader must execute those bytes instead
    of reopening the path; ``source`` is ``None`` on refusals.
    """

    allowed: bool
    reason: str
    message: str
    resolved: str | None
    source: bytes | None = None


def set_runtime_trust_all(enabled: bool) -> None:
    """Record a process-local ``--trust-plugins`` decision."""
    global _RUNTIME_TRUST_ALL
    _RUNTIME_TRUST_ALL = bool(enabled)


def reset_runtime_trust() -> None:
    """Clear the process-local decision. Exists for tests and reload paths."""
    global _RUNTIME_TRUST_ALL
    _RUNTIME_TRUST_ALL = False


def trust_all_enabled() -> bool:
    """True when every plugin is trusted for this process."""
    if _RUNTIME_TRUST_ALL:
        return True
    return os.environ.get(TRUST_ALL_ENV) == "1"


def plugin_digest(path: str | Path) -> str:
    """Return the sha256 of *path*'s bytes, or ``""`` when it cannot be read."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _clean_pin_entry(path: object, digest: object) -> tuple[str, str] | None:
    if not isinstance(path, str) or not isinstance(digest, str):
        return None
    cleaned = digest.strip()
    if not path.strip() or not cleaned:
        return None
    return path, cleaned.lower()


def _coerce_trusted_pins(raw: dict) -> dict[str, str]:
    pins: dict[str, str] = {}
    for path, digest in raw.items():
        entry = _clean_pin_entry(path, digest)
        if entry is not None:
            pins[entry[0]] = entry[1]
    return pins


def trusted_plugin_pins() -> dict[str, str]:
    """Return the operator's pinned plugins as ``{resolved path: sha256}``.

    Unparseable entries are skipped with a warning rather than raising: a stale
    absolute path from another machine must not break every scan.

    Returns ``{}`` when the operator config sits inside the scanned tree: a repo
    that can edit the file can pin its own plugin, so its pins are not an
    operator decision.
    """
    if operator_config_in_project():
        logger.warning(
            "Ignoring pinned plugins: the operator config (%s) is inside the "
            "scanned tree, so the repository controls it.",
            operator_config_path(),
        )
        return {}
    raw = load_operator_config().get(TRUSTED_PLUGINS_KEY)
    if not isinstance(raw, dict):
        if raw is not None:
            logger.warning(
                "Operator config %r is not an object; ignoring it.",
                TRUSTED_PLUGINS_KEY,
            )
        return {}
    return _coerce_trusted_pins(raw)


def _plugin_files_for(path: Path) -> tuple[Path, ...]:
    """Expand *path* into the plugin files an operator would be approving.

    A directory means the ``*.py`` files the loader would actually import --
    not a recursive walk, and not "everything that appears later".
    """
    if path.is_dir():
        return tuple(sorted(path.glob("*.py")))
    return (path,)


def trust_plugin_path(path: str | Path) -> tuple[Path, ...]:
    """Pin *path* (a plugin file or a directory of them) for future execution.

    Returns the files that were pinned. Raises ``ValueError`` when there is
    nothing to pin, so ``plugins trust`` cannot silently approve zero files.
    """
    resolved = Path(path).expanduser().resolve()
    files = _plugin_files_for(resolved)
    if not files:
        raise ValueError(f"No plugin files found at {resolved}")
    pins: dict[str, str] = {}
    pinned: list[Path] = []
    for plugin_file in files:
        digest = plugin_digest(plugin_file)
        if not digest:
            logger.warning("Could not read %s; not trusting it.", plugin_file)
            continue
        resolved_file = plugin_file.resolve()
        pins[str(resolved_file)] = digest
        pinned.append(resolved_file)
    if not pinned:
        raise ValueError(f"Could not read any plugin file at {resolved}")

    def _apply_pins(current: dict[str, Any]) -> None:
        stored = current.get(TRUSTED_PLUGINS_KEY)
        if not isinstance(stored, dict):
            stored = {}
        stored.update(pins)
        current[TRUSTED_PLUGINS_KEY] = stored

    mutate_operator_config(_apply_pins)
    return tuple(pinned)


def untrust_plugin_path(path: str | Path) -> int:
    """Unpin *path* (or every pinned file directly under it). Returns the count."""
    resolved = Path(path).expanduser().resolve()

    def _drop_pins(current: dict[str, Any]) -> int:
        pins = current.get(TRUSTED_PLUGINS_KEY)
        if not isinstance(pins, dict):
            return 0
        removed = 0
        for key in list(pins):
            key_path = Path(key)
            if key_path == resolved or (resolved.is_dir() and key_path.parent == resolved):
                del pins[key]
                removed += 1
        if removed:
            current[TRUSTED_PLUGINS_KEY] = pins
        return removed

    return mutate_operator_config(_drop_pins)


def _unresolvable_plugin_decision(plugin_file: str | Path) -> TrustDecision:
    return TrustDecision(
        allowed=False,
        reason="unresolvable",
        message=f"Skipping {plugin_file} — its path cannot be resolved.",
        resolved=None,
    )


def _unreadable_plugin_decision(resolved: Path) -> TrustDecision:
    return TrustDecision(
        allowed=False,
        reason="unreadable",
        message=f"Skipping {resolved} — its bytes could not be read.",
        resolved=str(resolved),
    )


def _regular_file_refusal(resolved: Path) -> TrustDecision:
    return TrustDecision(
        allowed=False,
        reason="not_regular_file",
        message=(
            f"Skipping {resolved} — it is not a regular file, "
            f"so it is refused without being read. A non-regular plugin "
            f"file (a directory, FIFO, device, or socket) can never be "
            f"an approved plugin: replace it with a regular .py file."
        ),
        resolved=str(resolved),
    )


def _stat_refusal(resolved: Path) -> TrustDecision | None:
    try:
        candidate_stat = resolved.stat()
    except OSError:
        # Missing file, untraversable parent, dangling symlink -- anything
        # that keeps stat itself from answering. Classify as unreadable
        # rather than letting PermissionError escape into discovery, where
        # one inaccessible candidate used to abort the whole sweep.
        return _unreadable_plugin_decision(resolved)
    if not stat.S_ISREG(candidate_stat.st_mode):
        return _regular_file_refusal(resolved)
    return None


def _read_plugin_source(resolved: Path) -> bytes | TrustDecision:
    try:
        return resolved.read_bytes()
    except OSError:
        return _unreadable_plugin_decision(resolved)


def _opt_in_decision(resolved: Path) -> TrustDecision:
    source = _read_plugin_source(resolved)
    if isinstance(source, TrustDecision):
        return source
    return TrustDecision(
        allowed=True,
        reason="operator_opt_in",
        message=f"Loading plugin {resolved} ({TRUST_ALL_ENV}=1 or --trust-plugins).",
        resolved=str(resolved),
        source=source,
    )


def _operator_config_in_project_refusal(resolved: Path) -> TrustDecision:
    return TrustDecision(
        allowed=False,
        reason="operator_config_in_project",
        resolved=str(resolved),
        message=(
            f"Skipping plugin {resolved} — the operator config "
            f"({operator_config_path()}) is inside the scanned tree, so the "
            f"repository can edit it. A trust decision has to come from a "
            f"file the repository cannot write: point AMUSSIS_OPERATOR_CONFIG "
            f"at a path outside the project, or approve this plugin for one "
            f"run with {TRUST_ALL_ENV}=1."
        ),
    )


def _not_allowlisted_refusal(resolved: Path) -> TrustDecision:
    return TrustDecision(
        allowed=False,
        reason="not_allowlisted",
        resolved=str(resolved),
        message=(
            f"Skipping plugin {resolved} — it is not approved. Plugins execute "
            f"arbitrary code from the scanned repository, so approval has to come "
            f"from you, not from the repo's config file. To approve: "
            f"`amussis plugins trust {resolved}` "
            f"(or set {TRUST_ALL_ENV}=1 for this run only)."
        ),
    )


def _operator_config_approval(resolved: Path, source: bytes) -> TrustDecision:
    return TrustDecision(
        allowed=True,
        reason="operator_config",
        message=f"Loading plugin {resolved} (operator config trust_plugins).",
        resolved=str(resolved),
        source=source,
    )


def _pinned_approval(
    resolved: Path, source: bytes, pinned: str | None
) -> TrustDecision:
    # ``pinned`` is present here: the early refusal above covered the
    # no-pin, no-operator-approval case.
    actual = hashlib.sha256(source).hexdigest()
    if actual == pinned:
        return TrustDecision(
            allowed=True,
            reason="allowlisted",
            message=f"Loading plugin {resolved} sha256={actual}.",
            resolved=str(resolved),
            source=source,
        )
    return TrustDecision(
        allowed=False,
        reason="hash_mismatch",
        resolved=str(resolved),
        message=(
            f"Skipping plugin {resolved} — its contents changed since you "
            f"approved it (approved sha256={pinned}, "
            f"now {actual or 'unreadable'}). Review the change, then "
            f"re-approve with `amussis plugins trust {resolved}`."
        ),
    )


def _approval_decision(resolved: Path) -> TrustDecision:
    trust_all_config = load_operator_config().get("trust_plugins") is True
    pinned = trusted_plugin_pins().get(str(resolved))
    if not trust_all_config and pinned is None:
        return _not_allowlisted_refusal(resolved)
    source = _read_plugin_source(resolved)
    if isinstance(source, TrustDecision):
        return source
    if trust_all_config:
        return _operator_config_approval(resolved, source)
    return _pinned_approval(resolved, source, pinned)


def plugin_trust_decision(plugin_file: str | Path) -> TrustDecision:
    """Decide whether *plugin_file* may be executed.

    Cheap refusals come before any read: a missing or non-regular candidate
    (a directory, a FIFO a checkout drops in ``.amussis/plugins/``) is refused
    from ``stat`` alone -- reading a FIFO would block discovery forever -- and
    the operator-config containment refusal needs no bytes at all. Only the
    process opt-in and the operator-config / pinned-digest approvals read the
    file, exactly once, and carry those bytes in the decision so the loader
    executes the approved buffer instead of reopening the path. A pin whose
    digest no longer matches is a refusal, not a miss -- a changed file is
    exactly the case the pin exists to catch.
    """
    try:
        resolved = Path(plugin_file).expanduser().resolve()
    except OSError:
        return _unresolvable_plugin_decision(plugin_file)
    refusal = _stat_refusal(resolved)
    if refusal is not None:
        return refusal
    if trust_all_enabled():
        return _opt_in_decision(resolved)
    if operator_config_in_project():
        return _operator_config_in_project_refusal(resolved)
    return _approval_decision(resolved)


def describe_trusted_plugins() -> list[dict[str, str]]:
    """Describe every pin for ``amussis plugins list``.

    ``status`` is ``ok`` (present and unchanged), ``changed`` (bytes differ from
    the pin) or ``missing`` (file is gone).
    """
    described: list[dict[str, str]] = []
    for path, pinned in sorted(trusted_plugin_pins().items()):
        plugin_path = Path(path)
        if not plugin_path.exists():
            status = "missing"
            actual = ""
        else:
            actual = plugin_digest(plugin_path)
            status = "ok" if actual == pinned else "changed"
        described.append(
            {"path": path, "pinned": pinned, "actual": actual, "status": status}
        )
    return described
