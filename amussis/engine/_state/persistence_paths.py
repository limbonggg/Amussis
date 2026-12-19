"""Security path predicates for state files.

Split out of ``engine._state.persistence``. Every answer is judged on the
*resolved* path: a write or a rename follows the link, so the predicates must
never let the spelling outrank the target.
"""

from __future__ import annotations

from pathlib import Path

_STATE_DIR_NAME = ".amussis"


def is_state_artifact_name(name: str) -> bool:
    """Whether *name* is one of the state file names this tool writes.

    The tool writes ``state.json`` and the per-language ``state-<lang>.json``
    (``engine._state.schema.get_state_file`` and the language helpers).

    A name is one conjunct, never a licence on its own.  It says nothing about
    who wrote the bytes, so it neither licenses moving a file out of the way
    (:func:`_is_tool_owned_state_file`) nor licensing writing one in place
    (:func:`is_addressable_state_path`, the gate behind ``--state``).  Both
    tests pair it with :func:`is_in_state_dir`.
    """
    return name == "state.json" or (
        name.startswith("state-") and name.endswith(".json")
    )


def detector_cache_path(state_path: Path) -> Path:
    """Return the single detector-cache artifact beside a state file.

    Every state stem pairs with the one ``cache.json``: payloads are keyed
    by language inside it (cache format v2), so a pinned ``--state`` file
    shares the artifact without sharing a language's subtree. The artifact
    is regenerable data — see ``docs/development/ARCHITECTURE.md`` §5.
    """
    return state_path.with_name("cache.json")

def resolve_state_path(path: Path | str) -> Path | None:
    """Resolve a possibly missing state path, or ``None`` when it cannot resolve.

    Python 3.13+ returns a partially resolved path for a symlink loop in
    non-strict mode instead of raising.  A strict pass therefore validates the
    resolved spelling; ``FileNotFoundError`` still returns that spelling
    because a state file (and even its ``.amussis`` parent) is allowed not
    to exist yet.
    """
    candidate = Path(path)
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return None
    try:
        resolved.resolve(strict=True)
    except FileNotFoundError:
        return resolved
    except (OSError, RuntimeError):
        return None
    return resolved

def _state_dir_for_resolved(resolved: Path) -> Path | None:
    """Return the nearest ``.amussis`` ancestor of an already-resolved path."""
    for parent in resolved.parents:
        if parent.name == _STATE_DIR_NAME:
            return parent
    return None

def is_in_state_dir(path: Path | str) -> bool:
    """Whether *path* sits inside some tree's ``.amussis`` state directory.

    The one directory predicate behind both state-path tests.  It is compared
    by name on the *resolved* path, so it never builds a state directory and
    never trusts a link: ``/tmp/link/state.json`` whose target is
    ``/home/me/state.json`` is judged by the target.

    An unresolvable path (a symlink loop, an unreadable ancestor) is *not* in a
    state directory -- the property cannot be proven, and both callers treat
    "not proven" as "not ours to touch".
    """
    resolved = resolve_state_path(path)
    return resolved is not None and _state_dir_for_resolved(resolved) is not None

def state_dir_anchor(path: Path | str) -> Path | None:
    """Return the project root whose ``.amussis`` addresses *path*.

    This is the anchor-returning form of :func:`is_addressable_state_path`:
    both conjuncts (a state-artifact name and a ``.amussis`` ancestor) are
    judged once on the resolved path.  ``None`` means the path is not provably
    a state artifact -- including when resolution itself fails -- never merely
    that the file does not exist yet.
    """
    resolved = resolve_state_path(path)
    if resolved is None or not is_state_artifact_name(resolved.name):
        return None
    state_dir = _state_dir_for_resolved(resolved)
    if state_dir is None:
        return None
    return state_dir.parent

def is_addressable_state_path(path: Path | str) -> bool:
    """Whether a ``--state`` flag may name *path* at all.

    Addressing and ownership are the same question -- "could this tool have
    written this file?" -- asked at two moments: before opening it, and before
    moving it aside.  So the addressing test is the ownership test's directory
    conjunct plus the name conjunct, and nothing else:

    * the name has to be one the tool writes (:func:`is_state_artifact_name`);
    * the file has to sit in a ``.amussis`` directory
      (:func:`is_in_state_dir`), which is what makes it addressable as *some*
      project's state -- ``cli._project_root_from_state_path`` re-anchors the
      active project to that directory's parent, so config, plan and history
      stay beside the state they belong to.

    Existence is deliberately not required: ``scan --state
    <other>/.amussis/state.json`` names a file the scan is about to create.

    A state-shaped name anywhere else -- ``/tmp/state.json``,
    ``~/state.json`` -- is somebody else's file that happens to be named like
    ours.  Accepting it opens a write door: the file is loaded, repaired, and
    OVERWRITTEN IN PLACE by the next save, truncating bytes this tool did not
    create.  That is the same loss the quarantine rename gate exists to
    prevent, one step earlier.

    Both conjuncts are judged on the *resolved* path, because a write follows
    the link.  Judging the name on the spelling and the directory on the target
    -- the split this replaced -- let ``<tree>/.amussis/state.json`` be a
    symlink to ``<tree>/.amussis/config.json``: the name looked like state,
    the target sat in a state directory, and the save truncated the config
    file.  A link is now judged by where it lands, the same rule
    :func:`_is_tool_owned_state_file` applies to a rename, so the two tests
    cannot drift apart again.
    """
    return state_dir_anchor(path) is not None

def _is_tool_owned_state_file(state_path: Path) -> bool:
    """Whether this tool wrote *state_path*, and may therefore move it aside.

    Only a file inside the tool's own ``.amussis`` directory counts: that
    directory is the sole place the state writers create paths, so anything in
    it is ours to move, and anything outside it is somebody else's file
    whatever it is named.

    A name is not evidence of ownership.  ``/tmp/state-foo.json`` is
    indistinguishable from a real state file by name alone, and renaming it
    away is the data loss this gate exists to prevent -- so a state-shaped name
    outside the state directory is preserved by :func:`_quarantine_copy`
    instead: the bytes are kept, and the file stays where its owner left it.
    The legacy flat layout (a ``state.json`` directly at a project root, see
    ``cli.py``'s ``_project_root_from_state_path``) is copy-only on the same
    rule, and that costs no evidence: the copy holds the corrupt bytes either
    way, and the next save overwrites a file that parses as empty state
    regardless of where the old bytes sit.

    The check is on the *resolved* path, so a symlink planted at a state path
    is judged by what it points at: a link to ``/etc/passwd`` is not the
    tool's state file, and moving the link aside would still take a file the
    user made out of the way at the other end.  The directory conjunct is the
    same one the addressing test uses (:func:`is_addressable_state_path`), so
    the two agree: a nominal name alone never licenses a touch of the file.
    """
    if state_path.is_symlink():
        return False
    try:
        resolved = state_path.resolve()
    except (OSError, RuntimeError):
        return False
    if not resolved.is_file():
        return False
    return is_in_state_dir(resolved)


def sibling_state_files(state_path: Path) -> list[Path]:
    """Per-language siblings beside the single doc, sorted for determinism.

    Consolidation triggers only for the canonical ``state.json`` inside an
    ``.amussis`` directory: an explicit ``--state .amussis/state-<lang>.json``
    stays a plain single-file load.
    """
    if state_path.name != "state.json" or state_path.parent.name != ".amussis":
        return []
    return sorted(
        path
        for path in state_path.parent.glob("state-*.json")
        if path.name != state_path.name and is_state_artifact_name(path.name)
    )
