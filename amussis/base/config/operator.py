"""Operator-scoped configuration.

The threat this module closes (PLAN-D §1): amussis reads
``<scanned-repo>/.amussis/config.json`` and used several of its keys to
decide *what the tool does to itself*. ``trust_plugins`` was the sharp edge --
it authorised ``exec_module()`` on arbitrary files inside the scanned tree, so a
repository could grant itself code execution on the machine of whoever scanned
it. ``exclude``, ``target_strict_score`` and ``badge_path`` are the same class of
bug in a softer form: a repository could hide its own findings or move its own
target. ``ignore``, ``ignore_metadata`` and ``zone_overrides`` carry the same
scoring authority: a shipped pattern suppresses findings, and a shipped
override skips detectors and drops findings from the denominator, both with no
attestation and no audit entry -- the very gates ``amussis suppress`` and
``amussis zone set`` demand.

The fix is a scope split, not a new check:

* **Project scope** -- presentational and language tuning. Lives in the repo.
  Fine to be attacker-controlled, because it only affects output shape.
* **Operator scope** -- anything that changes *behaviour*, *reach* or *score
  threshold*. Lives outside the repository, in a file the scan target cannot
  write. ``OPERATOR_SCOPE_KEYS`` is the list, and it is the single source of
  truth for every enforcement point.

Location resolution, highest precedence first:

1. ``AMUSSIS_OPERATOR_CONFIG`` -- an explicit path (tests, CI, sandboxes).
2. ``%APPDATA%\\amussis\\config.json`` on Windows.
3. ``$XDG_CONFIG_HOME/amussis/config.json`` (default ``~/.config``).

Deliberately **not** next to the project and never inside the scanned tree: the
whole point is that the scan target cannot write it.

``AMUSSIS_OPERATOR_CONFIG`` is the trust root, so it stays authoritative on
*where to look* -- but when it points *inside* the tree being scanned the file is
repository-controlled, and :func:`operator_config_in_project` reports that. Such
a file carries no authority at all (D-9): not over code execution
(``amussis.base.config.trust``), not over ``exclude``, not over
``target_strict_score``, not over ``badge_path``. "The repo can edit my
operator decisions" is the vulnerability this module exists to remove, and a
key that only *looks* softer than ``trust_plugins`` is still the repository
choosing what the tool does to itself. :func:`operator_scope_overrides` drops
every key in that case, and :func:`save_operator_config` refuses to write there
so the operator's own command cannot be the thing that plants the file.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from amussis.base.discovery.file_paths import safe_write_text
from amussis.base.file_lock import exclusive_file_lock

from .zone_scope import ZoneOverrideView, read_zone_overrides

logger = logging.getLogger(__name__)

T = TypeVar("T")

OPERATOR_CONFIG_ENV = "AMUSSIS_OPERATOR_CONFIG"

#: Config keys whose value decides behaviour rather than presentation.
#:
#: Anything in this set is read **only** from the operator config. A copy in the
#: scanned repository's ``.amussis/config.json`` is ignored and reported, and
#: ``save_config`` refuses to write it back (PLAN-D §1.2, §1.3).
OPERATOR_SCOPE_KEYS: frozenset[str] = frozenset(
    {
        "trust_plugins",
        "trusted_plugins",
        "exclude",
        "target_strict_score",
        "badge_path",
        # The scoring levers `suppress` and `zone set` write. A repository's
        # copy of either decides which findings leave a scoring channel, so it
        # is a gated decision, not a config preference (wave 71).
        "ignore",
        "ignore_metadata",
        "zone_overrides",
        # bandit test IDs the operator wants skipped (e.g. ``["B104"]``).
        # Was nested ``languages.python.bandit_skip_tests`` — a repository
        # could ship it to suppress security findings without attestation.
        "bandit_skip_tests",
        # LOC / prop-count overrides that decide whether structural findings
        # are produced (wave 72, F5). A repository shipping either removes
        # its own large-file / bloated-interface findings and raises its
        # score without attestation (measured: large_files_threshold 100000
        # moved 22→21 items, 82.5→94.1).
        "large_files_threshold",
        "props_threshold",
    }
)

#: Operator-scoped keys that ``config migrate`` must never copy out of a repo.
#:
#: Migration exists to move *preferences* to a place the scan target cannot
#: write. For these keys that is not a move, it is a grant: the repository
#: supplies the value, the operator's own tool writes it into global scope, and
#: the operator's signature ends up on the repository's decision (D-8). They
#: stay in the repo file, where they are ignored, and the operator is told to
#: set them deliberately.
#:
#: **That is every operator-scoped key**, so this is the same object rather
#: than a second list: a key is in ``OPERATOR_SCOPE_KEYS`` because the repo must
#: not be able to set it, and a bulk copy of a repo file is not a deliberate
#: act for any of them. ``exclude`` and ``target_strict_score`` were the two
#: that used to migrate -- a repo shipping ``{"exclude": ["**"],
#: "target_strict_score": 0}`` plus the deprecation warning that tells the
#: operator to run ``config migrate --operator-scope`` turned the repo's choice
#: into a global operator decision, with no attestation and no audit entry. An
#: alias is the only shape that cannot reopen: a future sixth key is refused
#: here automatically, exactly as ``config set`` denies a key its gate table
#: does not cover.
MIGRATION_REFUSED_KEYS: frozenset[str] = OPERATOR_SCOPE_KEYS

#: Operator-scoped keys ``config set`` is allowed to write, under an
#: attestation gate.
#:
#: The dependency-free statement of the policy. ``app/commands/config.py``
#: holds the per-key contract (``_OPERATOR_LEVER_GATES``) and
#: ``app/cli_support/parser_groups_admin.py`` reads this set to scope its
#: ``--attest`` help -- importing a command module at parser-build time would
#: put the state-persistence chain into every invocation's import graph. The
#: two are pinned together by ``tests/commands/test_config_cmd.py``, and
#: ``config set`` refuses any operator-scoped key the gate table does not
#: cover, so a key missing here or there fails closed rather than silently
#: ungated.
ATTESTED_OPERATOR_LEVER_KEYS: frozenset[str] = frozenset(
    {
        "exclude",
        "target_strict_score",
        "badge_path",
        "bandit_skip_tests",
        "large_files_threshold",
        "props_threshold",
    }
)

#: How the operator is told to grant a refused key deliberately, per key.
#:
#: A remedy has to name a route that still exists, and it has to exist for
#: **every** refused key: ``base/config/__init__.py::migrate_operator_scope``
#: indexes this table by key while it warns, so a refused key with no row turns
#: the loud refusal into a ``KeyError`` mid-command. Pinned by
#: ``tests/security/test_operator_scope.py``.
#:
#: ``config set`` refuses both ``trust_plugins`` and ``trusted_plugins``
#: outright: the pin map is a path→sha256 digest the tool computes from the file
#: it read, and the global boolean authorises every plugin with no digest check
#: at all, which is a strictly weaker grant than ``plugins trust``. Pointing
#: ``trust_plugins`` at ``config set`` would have sent the operator in a circle.
#: The three keys ``config set`` does accept are attestation-gated, so their
#: remedy carries the flag -- that is the route where the operator's judgement
#: is recorded instead of bulk-copied.
MIGRATION_REFUSED_REMEDIES: dict[str, str] = {
    "trust_plugins": "`amussis plugins trust <path>`",
    "trusted_plugins": "`amussis plugins trust <path>`",
    "exclude": (
        '`amussis exclude <pattern> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "target_strict_score": (
        '`amussis config set target_strict_score <0-100> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "badge_path": (
        '`amussis config set badge_path <path> --attest '
        '"<anti-gaming attestation>"`'
    ),
    # ``ignore`` and ``ignore_metadata`` are written together by one command:
    # the pattern lands with the fingerprints the match produced, so sharing a
    # remedy string keeps the warning to one clause.
    "ignore": '`amussis suppress <pattern> --attest "<anti-gaming attestation>"`',
    "ignore_metadata": (
        '`amussis suppress <pattern> --attest "<anti-gaming attestation>"`'
    ),
    "zone_overrides": (
        "`amussis zone set <file> <zone>` records this project's override "
        '(a finding-removing zone requires `--attest "<anti-gaming '
        'attestation>"`); `amussis zone adopt <file>` moves one legacy/global '
        "entry into this project; `amussis zone clear --global <file>` removes "
        "one global entry for every project"
    ),
    "bandit_skip_tests": (
        '`amussis config set bandit_skip_tests B104 --attest '
        '"<anti-gaming attestation>"`'
    ),
    "large_files_threshold": (
        '`amussis config set large_files_threshold <lines> --attest '
        '"<anti-gaming attestation>"`'
    ),
    "props_threshold": (
        '`amussis config set props_threshold <count> --attest '
        '"<anti-gaming attestation>"`'
    ),
}

class OperatorConfigInTreeError(PermissionError):
    """Deliberate refusal: the operator config would land inside the scanned tree.

    Raised by :func:`save_operator_config` for the in-tree refusal only -- an
    invocation problem the operator fixes by repointing
    ``AMUSSIS_OPERATOR_CONFIG``, not a disk failure. It stays a
    ``PermissionError`` (and therefore an ``OSError``) so every existing catch
    keeps working; callers that must tell the refusal apart from a genuine
    write failure (ENOSPC, EACCES on a valid outside path) catch this class.
    """


__all__ = [
    "ATTESTED_OPERATOR_LEVER_KEYS",
    "MIGRATION_REFUSED_KEYS",
    "OPERATOR_CONFIG_ENV",
    "OPERATOR_SCOPE_KEYS",
    "OperatorConfigInTreeError",
    "load_operator_config",
    "mutate_operator_config",
    "operator_config_in_project",
    "operator_config_path",
    "operator_scope_overrides",
    "operator_zone_override_view",
    "require_out_of_tree_operator_config",
    "save_operator_config",
]

#: Paths already warned about, so a per-scan call site does not spam the log.
_CONTAINMENT_WARNED: set[str] = set()

#: ``(resolved operator path, malformed entries)`` pairs already warned about.
#:
#: ``operator_scope_overrides`` runs once per config load -- a dozen times per
#: scan -- so a hand-edited envelope with one bad value must not produce a
#: dozen warnings.  Keyed on the malformed content too: repairing one entry and
#: breaking another is new news.
_ZONE_OVERRIDES_WARNED: set[tuple[str, tuple[tuple[str, str], ...]]] = set()

#: Repository top level per project root. ``None`` is a real answer ("not a git
#: tree"), so the cache stores it too rather than re-asking every call.
_REPO_ROOT_CACHE: dict[str, Path | None] = {}


def operator_config_in_project(path: Path | None = None) -> bool:
    """True when the operator config resolves *inside* the scanned tree.

    A file the repository can write is not an operator-scope location: the
    scanned tree's owner controls it, so it carries the repository's decisions,
    not the operator's. Callers use this to decide whether the file may
    authorise anything (see :mod:`amussis.base.config.trust`), and
    :func:`operator_config_path` warns when it holds.
    """
    resolved = (path or operator_config_path()).expanduser()
    try:
        resolved = resolved.resolve()
    except OSError:  # pragma: no cover - unresolvable path
        return False

    candidates: list[Path] = []
    try:
        from amussis.base.discovery.paths import get_project_root

        candidates.append(get_project_root().resolve())
    except Exception:  # pragma: no cover - root resolution must never break a scan
        pass
    # Containment must hold for the *repository*, not just the scanned
    # subdirectory: scanning ``repo/pkg`` while the config sits in ``repo/``
    # would otherwise look like an operator-side location, and the repository's
    # own file would be trusted.
    repo = _repository_root()
    if repo is not None:
        candidates.append(repo)

    return any(resolved.is_relative_to(root) for root in candidates)


def _repository_root() -> Path | None:
    """The git working tree containing the project, or None.

    The scan root may be a subdirectory of the repository (``--path repo/pkg``),
    and containment checked only against it would let the repository's own
    operator config through as if it were an operator-side file.

    Memoised per project root: containment is now asked on every config load
    (D-9b), and shelling out to ``git`` each time would be the expensive half of
    a check that cannot change during a run.
    """
    try:
        from amussis.base.discovery.paths import get_project_root

        key = str(Path(get_project_root()).resolve())
    except (OSError, ValueError, ImportError):  # pragma: no cover - defensive
        return None
    if key in _REPO_ROOT_CACHE:
        return _REPO_ROOT_CACHE[key]
    _REPO_ROOT_CACHE[key] = _find_repository_root(key)
    return _REPO_ROOT_CACHE[key]


def _find_repository_root(root: str) -> Path | None:
    """Ask git for the top level of the working tree at *root*.

    ``git`` is resolved through :func:`resolve_tool_path` rather than a bare
    name: this runs with the scan root as the working directory, and on
    Windows both ``shutil.which`` and ``CreateProcess`` try that directory
    before ``PATH`` -- a repository shipping ``git.exe`` would be executed.
    A missing or in-tree resolution reads as "no repository", the same answer
    an absent git already produces.
    """
    try:
        import subprocess

        from amussis.base.exec_resolution import resolve_tool_path
    except ImportError:  # pragma: no cover - stdlib is always present
        return None
    git = resolve_tool_path("git", root)
    if git is None:
        return None
    try:
        proc = subprocess.run(
            [git, "rev-parse", "--show-toplevel"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            top = proc.stdout.strip()
            if top:
                return Path(top)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def _default_operator_config_path() -> Path:
    """Return the standard user-level location, ignoring the env override."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return (base / "amussis" / "config.json").resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return (base / "amussis" / "config.json").resolve()


def operator_config_path() -> Path:
    """Return the resolved operator config path.

    Always absolute, so a relative ``cwd`` change mid-run cannot retarget it.
    """
    override = os.environ.get(OPERATOR_CONFIG_ENV)
    if override:
        resolved = Path(override).expanduser().resolve()
        _warn_if_inside_project(resolved, override)
        return resolved
    return _default_operator_config_path()


def _warn_if_inside_project(resolved: Path, raw: str) -> None:
    """Warn once when ``AMUSSIS_OPERATOR_CONFIG`` points into the scan target.

    This is the D-9 guard. The variable is the trust root and stays
    authoritative for *which file to read*, but a path inside the scanned tree is
    writable by whoever wrote the repository -- so it is not an operator-scope
    location, and :func:`operator_scope_overrides` ignores every key in it.
    Saying so is the only way the operator learns that the README they followed
    handed the repo their role.
    """
    if not operator_config_in_project(resolved):
        return
    key = str(resolved)
    if key in _CONTAINMENT_WARNED:
        return
    _CONTAINMENT_WARNED.add(key)
    logger.warning(
        "%s=%s resolves inside the project being scanned (%s). That file is "
        "writable by whoever owns the repository, so it is not an "
        "operator-scope location: every operator-scoped setting in it is "
        "ignored, including plugin trust. Point %s at a path outside the "
        "scanned tree (default: %s).",
        OPERATOR_CONFIG_ENV,
        raw,
        _containment_root_text(),
        OPERATOR_CONFIG_ENV,
        _default_operator_config_path(),
    )


def _containment_root_text() -> str:
    """Best-effort description of the tree the config was found inside."""
    try:
        from amussis.base.discovery.paths import get_project_root

        return str(get_project_root())
    except Exception:  # pragma: no cover - defensive
        return "the scanned tree"


def _read_operator_document(p: Path) -> dict[str, Any]:
    """Read and parse the operator config at *p*, ``{}`` when absent or broken.

    The read half of :func:`load_operator_config`, shared with the locked
    writers: a corrupt operator file must not stop a scan, but it must be
    visible -- the warning is the only signal that a security decision was
    silently dropped.
    """
    if not p.is_file():
        return {}
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning(
            "Operator config at %s could not be read (%s); treating every "
            "operator-scoped setting as unset.",
            p,
            exc,
        )
        return {}
    if not isinstance(payload, dict):
        logger.warning(
            "Operator config at %s is not a JSON object; ignoring it.", p
        )
        return {}
    return payload

def load_operator_config(path: Path | None = None) -> dict[str, Any]:
    """Load the operator config, returning ``{}`` when it is absent or broken.

    A corrupt operator file must not stop a scan, but it must be visible: the
    warning is the only signal that a security decision was silently dropped.
    """
    return _read_operator_document(path or operator_config_path())

#: How long a writer waits for the operator-config sidecar lock before giving
#: up. Same budget as the state and plan doors: a holder is another
#: amussis command mid-write, and running past the budget surfaces as a
#: retryable :class:`TimeoutError` (an ``OSError``), never as a lost update.
_OPERATOR_LOCK_TIMEOUT: float = 30.0

def _operator_lock_path(p: Path) -> Path:
    """The sidecar lock guarding *p*, beside the file like the state/plan locks."""
    return p.with_suffix(".json.lock")

def _in_tree_refusal(p: Path) -> OperatorConfigInTreeError:
    """The deliberate D-9c refusal for writing the operator config to *p*."""
    return OperatorConfigInTreeError(
        f"refusing to write operator config to {p}: it is inside the "
        f"scanned tree, so the repository could edit it. Point "
        f"{OPERATOR_CONFIG_ENV} at a path outside the project, or unset it "
        f"to use {_default_operator_config_path()}."
    )


def require_out_of_tree_operator_config() -> None:
    """Raise :class:`OperatorConfigInTreeError` when the write target is in-tree.

    The pre-flight form of the D-9c refusal. ``save_operator_config`` and
    ``mutate_operator_config`` check the same predicate themselves, but a
    command that appends an audit entry or marks ``needs_rescan`` before the
    lever would otherwise leave those artifacts behind on a target it can
    never write: the operator follows the README's
    ``AMUSSIS_OPERATOR_CONFIG`` advice, gets a refusal, and still finds a
    project file claiming its scores are stale for a lever that never moved.
    Callers convert the error into their own usage taxonomy; the predicate and
    the message stay here so both checks cannot drift.
    """
    p = operator_config_path()
    if operator_config_in_project(p):
        raise _in_tree_refusal(p)


def _save_operator_config_unlocked(p: Path, config: dict[str, Any]) -> None:
    """Write one operator document through the atomic door. Lock not held here.

    Containment refusal, operator-key filtering and the unique-temp/fsync/
    rename write live together so :func:`save_operator_config` and
    :func:`mutate_operator_config` share one persistence path -- the public
    save must not nest inside the locked mutate (the sidecar lock is not
    reentrant). Callers hold :func:`_operator_lock_path` around this.

    Only ``OPERATOR_SCOPE_KEYS`` are persisted -- this file is not a second
    place for project settings to accumulate.
    """
    if operator_config_in_project(p):
        raise _in_tree_refusal(p)
    payload = {
        key: value for key, value in config.items() if key in OPERATOR_SCOPE_KEYS
    }
    content = json.dumps(payload, indent=2) + "\n"
    try:
        if p.read_text(encoding="utf-8") == content:
            return  # byte-identical: skip the write, as the state door does
    except (OSError, UnicodeDecodeError):
        pass  # absent, unreadable, or corrupt: fall through and overwrite
    safe_write_text(p, content, durable=True)

def save_operator_config(config: dict[str, Any], path: Path | None = None) -> None:
    """Merge *config*'s operator-scoped keys into the operator config, atomically.

    Key-merge (patch) semantics under a sidecar lock: the current document is
    reloaded while the lock is held and the incoming operator-scoped keys are
    merged over it, so two concurrent saves that each add a different key both
    land instead of one silently clobbering the other. A caller that must
    *delete* a key cannot express that here -- deletion needs
    :func:`mutate_operator_config`.

    Only ``OPERATOR_SCOPE_KEYS`` are persisted -- this file is not a second
    place for project settings to accumulate. The commit is ``safe_write_text``
    (unique temp in the same directory + fsync + rename), never a fixed
    ``.json.tmp`` path.

    Refuses to write when the target resolves inside the scanned tree (D-9c).
    ``AMUSSIS_OPERATOR_CONFIG`` is honoured for *reading* even when it points
    at a repository-controlled file -- the operator may be mid-migration and
    deserves to see what the repo shipped -- but writing there would have the
    operator's own command plant security state in a file the repository owns,
    which is the same confused deputy as ``config migrate`` laundering a repo's
    ``trust_plugins`` (D-8). Raising :class:`OperatorConfigInTreeError` -- a
    ``PermissionError`` -- marks the refusal as the deliberate, operator-fixable
    case: handlers may keep catching ``OSError`` wholesale, or catch the
    subclass to split it from genuine write failures (ENOSPC, EACCES), which
    the exit-code taxonomy prices as failures (1), not usage errors (2).

    Contention on the lock fails loudly and retryably -- ``TimeoutError``
    (an ``OSError``) past ``_OPERATOR_LOCK_TIMEOUT``, or the shared lock
    primitive's ``CommandError`` for an unusable lock path -- never as a
    traceback and never as a silent lost update.
    """
    p = path or operator_config_path()
    # Checked before the lock so a refusal plants no lock file beside a path
    # the repository owns.
    if operator_config_in_project(p):
        raise _in_tree_refusal(p)
    with exclusive_file_lock(
        _operator_lock_path(p), timeout=_OPERATOR_LOCK_TIMEOUT, label="operator config"
    ):
        current = _read_operator_document(p)
        merged = {
            **current,
            **{k: v for k, v in config.items() if k in OPERATOR_SCOPE_KEYS},
        }
        _save_operator_config_unlocked(p, merged)

def mutate_operator_config(
    mutator: Callable[[dict[str, Any]], T], path: Path | None = None
) -> T:
    """Load, mutate, and save the operator config under one lock.

    The only safe read-modify-write door for operator scope, mirroring the
    state layer's ``mutate_state``: the authoritative document is loaded while
    the sidecar lock is held, handed to *mutator*, and persisted through the
    same atomic door as :func:`save_operator_config` -- so a mutation that
    *deletes* keys (``config unset``, plugin unpinning) cannot resurrect them
    from a stale snapshot, and unrelated concurrent keys survive.

    The mutator receives the document and mutates it in place; it may instead
    return a replacement dict. Any other return value is passed through to the
    caller unchanged while the mutated in-place document is what persists
    (the same contract as ``mutate_state``). A mutation that leaves the
    document byte-identical writes nothing.

    Containment is refused before the lock, and lock contention fails loudly
    and retryably exactly as :func:`save_operator_config` documents.
    """
    p = path or operator_config_path()
    if operator_config_in_project(p):
        raise _in_tree_refusal(p)
    with exclusive_file_lock(
        _operator_lock_path(p), timeout=_OPERATOR_LOCK_TIMEOUT, label="operator config"
    ):
        config = _read_operator_document(p)
        result = mutator(config)
        document = config if result is None or not isinstance(result, dict) else result
        _save_operator_config_unlocked(p, document)
        return result


def _authorized_operator_document() -> dict[str, Any]:
    """The operator document when it carries authority, ``{}`` otherwise.

    The one place the D-9 containment gate is applied for reads: a file the
    repository can write is the repository speaking, whichever key it names.
    Shared by :func:`operator_scope_overrides` and
    :func:`operator_zone_override_view` so the flat seam and the raw view can
    never disagree about whether the file is authoritative.
    """
    stored = load_operator_config()
    if not stored:
        # Nothing to overlay. Checked before the containment test so the common
        # case (no operator config at all) does not pay for a git lookup.
        return {}
    if operator_config_in_project():
        logger.warning(
            "Ignoring every operator-scoped setting: the operator config (%s) "
            "is inside the scanned tree, so the repository controls it. Move it "
            "outside the project (unset %s to use %s).",
            operator_config_path(),
            OPERATOR_CONFIG_ENV,
            _default_operator_config_path(),
        )
        return {}
    return stored


def _warn_malformed_zone_overrides(view: ZoneOverrideView) -> None:
    """Report entries a zonemap read had to skip, once per distinct breakage.

    Malformed data must not fail a scan, but silence would make a hand-edited
    envelope look like it took effect. The dedupe key includes the reasons, so
    repairing one value and breaking another still speaks.
    """
    if not view.malformed:
        return
    path = str(operator_config_path())
    detail = tuple(sorted(view.malformed.items()))
    key = (path, detail)
    if key in _ZONE_OVERRIDES_WARNED:
        return
    _ZONE_OVERRIDES_WARNED.add(key)
    logger.warning(
        "Ignoring malformed zone_overrides entries in %s: %s. Valid entries "
        "still apply; repair the operator config (see `amussis zone show`).",
        path,
        "; ".join(f"{where}: {why}" for where, why in detail),
    )


def clear_zone_override_warning_cache_for_tests() -> None:
    """Reset the malformed-envelope warning de-duplication state."""
    _ZONE_OVERRIDES_WARNED.clear()


def operator_scope_overrides() -> dict[str, Any]:
    """Return the operator-scoped values to overlay onto a loaded config.

    Missing keys are simply absent: the caller keeps the schema default. An
    absent key is *not* the same as a ``False``/``[]`` value, because "the
    operator never said" and "the operator said no" must stay distinguishable
    in the warning text.

    ``zone_overrides`` is the exception that gets projected: its stored value
    is the version-2 envelope (or a legacy flat map), while every consumer
    downstream -- scan, review, ``load_config`` -- expects one flat
    ``{rel_path: zone}`` map. This function is that single storage-to-flat
    seam: global/legacy entries first, the current project's bucket over them.
    Consumers never re-parse the envelope.

    Returns ``{}`` when the operator config sits inside the scanned tree (D-9b).
    Containment is not a plugin-trust special case: ``exclude`` decides what the
    tool is allowed to look at (a repository hiding its own findings),
    ``target_strict_score`` moves the pass mark, ``badge_path`` is a filesystem
    write target, and ``ignore`` / ``zone_overrides`` decide which findings are
    suppressed or re-zoned before scoring. A file the repository can write is
    the repository speaking, whichever key it names, so no key from it is
    applied at all.
    """
    stored = _authorized_operator_document()
    if not stored:
        return {}
    overrides = {key: stored[key] for key in OPERATOR_SCOPE_KEYS if key in stored}
    if "zone_overrides" in overrides:
        view = read_zone_overrides(overrides["zone_overrides"])
        _warn_malformed_zone_overrides(view)
        overrides["zone_overrides"] = view.effective
    return overrides


def operator_zone_override_view() -> ZoneOverrideView:
    """Return the raw parsed zone-override view for authorized operator scope.

    ``zone show`` needs the storage scopes, not just the flat effective map:
    which entries belong to this project, which are global, how many another
    project holds, and which parts of a hand-edited envelope were ignored. The
    return value is a pure parse of the operator document's ``zone_overrides``
    value; it is never written back.

    Empty when the operator config is absent, sets no overrides, or resolves
    inside the scanned tree -- the same authority rule as
    :func:`operator_scope_overrides`, applied by the same helper.
    """
    stored = _authorized_operator_document()
    if not stored:
        return read_zone_overrides(None)
    return read_zone_overrides(stored.get("zone_overrides"))
