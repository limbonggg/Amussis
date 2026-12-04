"""State-path and scan-gating helpers for command modules."""

from __future__ import annotations
import argparse
from pathlib import Path

from amussis.app.commands.helpers.lang import auto_detect_lang_name
from amussis.base.exception_sets import (
    ScanRequiredError,
    TargetOutsideProjectError,
    UsageError,
)
from amussis.base.discovery.paths import get_project_root, is_within
from amussis.engine._state.persistence import is_addressable_state_path
from amussis.engine._state.schema import (
    scan_inventory_available,
    scan_metrics_available,
)


def _sole_existing_lang_state_file() -> Path | None:
    """Return the only existing language-specific state file, if unambiguous."""
    state_dir = get_project_root() / ".amussis"
    if not state_dir.exists():
        return None
    candidates = sorted(path for path in state_dir.glob("state-*.json") if path.is_file())
    if len(candidates) == 1:
        return candidates[0]
    return None


def _allow_lang_state_fallback(args: argparse.Namespace) -> bool:
    """Whether command can safely fallback to the sole existing lang state file."""
    return getattr(args, "command", None) != "scan"


def refuse_empty_target_args(args: argparse.Namespace) -> None:
    """Refuse an empty ``--path`` / ``--state`` instead of absorbing it.

    ``Path("")`` is ``Path(".")``, so the historical falsy/``is not None``
    guards let an unset shell expansion (``--path "$TARGET"``) silently scan
    the whole project root, and ``--state "$OUT"`` silently fall back to the
    inferred ``state-<lang>.json``.  The wrapper's intent is unknowable, so
    an empty value is bad input (exit 2), matching ``--path " "`` which the
    finder already refuses.
    """
    if getattr(args, "path", None) == "":
        raise UsageError(
            "--path must name a directory; an empty value is not a path. "
            "Pass a real directory, or omit --path to use the detected default."
        )
    if getattr(args, "state", None) == "":
        raise UsageError(
            "--state must name a file; an empty value is not a path. "
            "Pass a real file, or omit --state to use the inferred state file."
        )

def refuse_empty_output_arg(args: argparse.Namespace) -> None:
    """Refuse an empty ``--output`` instead of absorbing it as "no output".

    ``--output "$OUT"`` with an unset shell variable used to reach commands
    whose ``None``/falsy checks treated the empty string as if the flag had
    never been passed: the payload printed to stdout, the promised file was
    never written, and the invocation exited 0.  ``plan`` already refuses it
    inside its command, but every ``--output`` declaration shares the same
    meaning, so the guard lives once here and ``cli.main`` applies it before
    any state is loaded or dispatched.
    """
    output = getattr(args, "output", None)
    if output is not None and not output.strip():
        raise UsageError(
            "--output must name a file; an empty value is not a path. "
            "Pass a real file, or omit --output to print to stdout."
        )


def state_path(args: argparse.Namespace) -> Path | None:
    """Get state file path from args, or None for default.

    An explicit ``--state`` is containment-checked first: the file it names is
    written by every command that reaches this function, so a path outside the
    project is refused rather than loaded (see
    :func:`refuse_state_path_outside_project`).
    """
    path_arg = getattr(args, "state", None)
    if path_arg is not None and path_arg != "":
        refuse_state_path_outside_project(
            path_arg, command=getattr(args, "command", None) or "amussis"
        )
        return Path(path_arg)
    lang_name = getattr(args, "lang", None)
    if not lang_name:
        lang_name = auto_detect_lang_name(args)
    if lang_name:
        resolved = get_project_root() / ".amussis" / f"state-{lang_name}.json"
        if resolved.exists() or not _allow_lang_state_fallback(args):
            return resolved
        fallback = _sole_existing_lang_state_file()
        if fallback is not None:
            return fallback
        return resolved

    if _allow_lang_state_fallback(args):
        fallback = _sole_existing_lang_state_file()
        if fallback is not None:
            return fallback
    return None



def _outside_project(path: Path | str) -> tuple[bool, Path, Path]:
    """Whether *path* resolves inside the active project root.

    Returns ``(inside, shown, project_root)``.  ``shown`` is the path to put in
    the refusal message: the resolved path when it could be resolved, and the
    spelling the caller typed when it could not (a symlink loop makes
    ``Path.resolve`` raise on 3.11/3.12).  An unresolvable path is reported as
    outside -- it cannot be proven to be the project's own, and the refusal has
    to name something the user recognises.
    """
    project_root = get_project_root().resolve()
    try:
        resolved = Path(path).resolve()
    except (OSError, RuntimeError):
        return False, Path(path), project_root
    inside = resolved == project_root or is_within(resolved, project_root)
    return inside, resolved, project_root


def refuse_state_path_outside_project(path: Path | str, *, command: str) -> None:
    """Refuse a ``--state`` file this tool could never have written.

    ``--state`` is a write door, not a read-only pointer: the file it names is
    loaded, repaired, moved aside when it does not parse, and overwritten IN
    PLACE by the next save.  Any path was accepted, so ``status --state
    ~/notes.txt`` renamed the notes out of existence on a parse failure, and
    ``/etc/hostname`` was one flag away from gone.

    What is legitimate to name is exactly what the tool itself writes, and that
    is two conjuncts, never one:

    * a file inside the active project -- its own state, however it is spelled;
    * a state artifact -- ``state.json`` / ``state-<lang>.json`` -- sitting in
      some tree's ``.amussis`` directory.  That is how another project's
      state is addressed: ``cli.py`` re-anchors the root to the directory's
      parent, so config, plan and history stay beside the state they belong to.

    A state-shaped name outside any ``.amussis`` directory -- ``/tmp/state.json``,
    ``~/state.json`` -- is a user file that happens to be named like ours.  The
    name alone used to clear this gate, and then the file was loaded, repaired
    and truncated in place: the same loss the quarantine rename gate prevents,
    one step earlier and without the rename.  Addressing and ownership are now
    the same test (see
    :func:`amussis.engine._state.persistence.is_addressable_state_path`), so
    a nominal name licenses nothing.
    """
    inside, shown, project_root = _outside_project(path)
    if inside or is_addressable_state_path(shown):
        return
    raise TargetOutsideProjectError(
        "The --state file is neither inside the active project nor a state file\n"
        "inside a .amussis/ directory, so it is refused.  The state file is\n"
        "not read-only input: it is repaired on load, moved aside when it does\n"
        "not parse, and overwritten by the next save -- so any other path is a\n"
        "file this tool did not create and must not touch.\n"
        f"  --state:  {shown}\n"
        f"  project:  {project_root}\n"
        "Name a state file inside a .amussis/ directory instead:\n"
        "  <project>/.amussis/state.json\n"
        "  <project>/.amussis/state-<lang>.json\n"
        "or make the other tree the active project:\n"
        f"  cd <project> && amussis {command}\n"
        f"  AMUSSIS_ROOT=<project> amussis {command}\n"
        "Another project's own state file is accepted as it stands: sitting in\n"
        "its .amussis/ is what re-anchors the project, so config, plan and\n"
        "history stay beside the state they belong to.  A state-shaped name\n"
        "anywhere else is somebody else's file -- the name does not make it one\n"
        "this tool may overwrite."
    )


def refuse_move_path_outside_project(path: Path | str, *, role: str) -> None:
    """Refuse a move endpoint outside the active project root.

    A move rewrites the tree: the source leaves the project and the
    destination arrives somewhere the project cannot track -- while the import
    rewrite that makes the move meaningful only covers files inside the
    project.  A move that crosses the boundary therefore leaves stale imports
    on one side and an untracked file on the other.
    """
    inside, shown, project_root = _outside_project(path)
    if inside:
        return
    raise TargetOutsideProjectError(
        f"The move {role} is outside the active project root, so it is refused.\n"
        "A move rewrites both ends of the path -- the source leaves the tree\n"
        "and the destination is created where it lands -- and import references\n"
        "are only rewritten inside the project.\n"
        f"  {role + ':':<11} {shown}\n"
        f"  {'project:':<11} {project_root}\n"
        "Keep both ends of a move inside one project: pass paths relative to the\n"
        "project root, or name the project for this run with\n"
        "  AMUSSIS_ROOT=<project> amussis move <source> <dest>"
    )


def refuse_move_source_outside_source_dir(
    link: Path | str, *, target: Path, source_root: Path
) -> None:
    """Refuse a move source file a symlink moved outside the directory being moved.

    ``move <dir> <dest>`` collects every source file by resolving it, then
    derives its new path from ``relative_to(source_root)``.  A symlink inside
    the directory whose target sits elsewhere -- ``pkg/util.py ->
    /home/me/shared/util.py`` -- resolves outside, so the relative computation
    raises ``ValueError`` and the command died with a traceback and exit ``1``.
    Containment never broke (both ends of the move are checked against the
    project before anything is read, planned or written); the taxonomy did, and
    exit ``1`` reads as a tool crash to every wrapper.

    The escape is also unplanable on its merits: the target has no position
    relative to the source directory, so there is no destination to plan it to,
    and moving it would rewrite a file this project does not track while the
    imports that point at it here go stale.  So it comes out as the same usage
    refusal (exit ``2``) as every other move that crosses a boundary.
    """
    raise TargetOutsideProjectError(
        "The move source is a symlink whose target leaves the directory being\n"
        "moved, so it is refused.  A directory move plans each file's new path\n"
        "from its position inside the source directory; a target outside it has\n"
        "no such position, and rewriting it would touch a file this project does\n"
        "not track while its imports here go stale.\n"
        f"  link:      {link}\n"
        f"  target:    {target}\n"
        f"  source:    {source_root}\n"
        "Replace the symlink with a real file, or move the target inside the\n"
        "source directory, then rerun.  To relocate the target itself, name it\n"
        "as a file move with both ends inside the project:\n"
        "  amussis move <file> <dest>"
    )


def refuse_target_outside_state_root(
    args: argparse.Namespace, path: Path | str, *, command: str
) -> None:
    """Refuse a target whose findings would be stored in another project's state.

    ``--path`` changes what is read, never where results are written:
    :func:`state_path` resolves ``get_project_root() / ".amussis"`` and the
    root is the environment/CWD.  A write-capable command pointed at another
    tree therefore records that tree's findings in *this* project's state, and
    ``autofix`` additionally rewrites the other tree before reporting the result
    here.  A clean target scanned from a dirty project then reports the dirty
    project as 100.0: a perfect score for code nobody measured.

    A subdirectory is a legal target -- its results belong to the enclosing
    project.  An explicit ``--state`` defers this check ONLY when it names a
    file outside the active project: there the caller has taken responsibility
    for the destination, and ``state_path`` has already bounded the override to
    a state file inside some tree's ``.amussis`` directory, which re-anchors
    the project to that tree so the findings still land in the state's own
    project.  A ``--state`` INSIDE the active project is not an escape hatch at
    all -- it is the destination this check protects -- so it must not disable
    the comparison: ``scan --path /projB --state .amussis/state.json`` writes
    projB's findings into projA's scores, and ``autofix`` additionally rewrites
    projB's files while reporting into projA.

    Only ``args.state`` counts.  ``cli._load_shared_runtime`` always attaches a
    ``CommandRuntime`` whose ``state_path`` is the *inferred* cwd-based file, so
    honouring a supplied runtime here would switch the guard off on every real
    invocation while leaving test fixtures green.
    """
    state_arg = getattr(args, "state", None)
    if state_arg:
        inside, _, _ = _outside_project(state_arg)
        if not inside:
            return
    project_root = get_project_root().resolve()
    resolved = Path(path).resolve()
    if resolved == project_root or is_within(resolved, project_root):
        return
    if getattr(args, "by_language", False):
        state_remedy = (
            "--by-language writes one state-<lang>.json per language, so --state\n"
            "does not apply to it; run from the target or set AMUSSIS_ROOT."
        )
    else:
        state_remedy = (
            "Or pass --state <target>/.amussis/state-<lang>.json: another\n"
            "project's own state file re-anchors the project, so the findings\n"
            "and the state that describes them stay together."
        )
    raise TargetOutsideProjectError(
        f"{command.capitalize()} target is outside the active project root, so\n"
        "its results cannot be stored in this project's state.\n"
        f"  target:  {resolved}\n"
        f"  project: {project_root}\n"
        "State lives in <project>/.amussis by default, so running this here\n"
        "would write findings about different code into this project's scores,\n"
        "plan and history.\n"
        "Run from the target instead:\n"
        f"  cd {resolved} && amussis {command}\n"
        "Or make it the active project for this run:\n"
        f"  AMUSSIS_ROOT={resolved} amussis {command} --path {resolved}\n"
        f"{state_remedy}"
    )


def require_issue_inventory(state: dict) -> None:
    """Refuse the command when no scan has produced an issue inventory.

    Raises :class:`ScanRequiredError` (exit ``3``, message on stderr) rather than
    printing and returning: the old boolean let every caller ``return`` and exit
    ``0``, so ``--format json`` emitted prose with a success code.
    """
    if not scan_inventory_available(state):
        raise ScanRequiredError("No scans yet. Run: amussis scan")


def require_scan_metrics(state: dict) -> None:
    """Refuse the command when no completed scan left usable metrics."""
    if not scan_metrics_available(state):
        raise ScanRequiredError(
            "No completed scan metrics yet. Run: amussis scan"
        )


__all__ = [
    "refuse_empty_output_arg",
    "refuse_empty_target_args",
    "refuse_move_path_outside_project",
    "refuse_move_source_outside_source_dir",
    "refuse_state_path_outside_project",
    "require_issue_inventory",
    "require_scan_metrics",
    "state_path",
]
