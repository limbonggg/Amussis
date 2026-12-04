"""Rotate ``plan.json.bak`` once per multi-save command invocation.

``save_plan`` rotates the backup on every save by default, so a command that
saves twice ends up with the intermediate document in the backup rather than
the one the command started from. Literal ``rotate_backup=False`` at the later
call sites cannot express which save is the first one, because the early saves
sit behind branches: ``_ensure_triage_queue`` returns early when the stages
are already queued, and ``ensure_triage_started`` only runs when triage is not
yet in the queue. The transaction tracks it instead: the first save through
this object rotates, every later save passes ``rotate_backup=False`` — the
exact contract ``engine/_plan/persistence.py`` documents, made branch-safe.

Rotation is tracked **per file**, not per invocation: a ``--state`` outside
the default directory makes one command write two different ``plan.json``
files, and each file's backup must rotate independently. A save of the
default plan must not suppress the first save of a custom plan (or vice
versa).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.engine.plan_state import PlanModel, get_plan_file

PlanSaveFn = Callable[..., None]


class PlanSaveTransaction:
    """Save plans repeatedly while rotating each file's backup only once.

    One instance belongs to one command invocation (or one services bundle):
    the first save to a given plan file rotates its backup, later saves to
    that file do not. A save is recorded even when the caller passes
    ``rotate_backup=False`` itself — the transaction has written the file, so
    a later save must never rotate over whatever backup that first write
    preserved.
    """

    __slots__ = ("_save", "_rotated_files")

    def __init__(self, save: PlanSaveFn) -> None:
        self._save = save
        self._rotated_files: set[Path] = set()

    @staticmethod
    def _key(path: Path | None) -> Path:
        return (Path(path) if path is not None else get_plan_file()).resolve()

    @property
    def rotated(self) -> bool:
        """Whether this transaction has written any plan file yet."""
        return bool(self._rotated_files)

    def rotated_at(self, path: Path | None = None) -> bool:
        """Whether this transaction already wrote ``path`` (default plan if None)."""
        return self._key(path) in self._rotated_files

    def save(
        self,
        plan: PlanModel,
        path: Path | None = None,
        *,
        rotate_backup: bool = True,
    ) -> None:
        """Persist ``plan``; rotate this file's backup only on its first save."""
        rotate = rotate_backup and not self.rotated_at(path)
        if path is None:
            self._save(plan, rotate_backup=rotate)
        else:
            self._save(plan, path, rotate_backup=rotate)
        self._rotated_files.add(self._key(path))

    def __call__(
        self,
        plan: PlanModel,
        path: Path | None = None,
        *,
        rotate_backup: bool = True,
    ) -> None:
        """Alias of :meth:`save` so the object drops in as a save callable."""
        self.save(plan, path, rotate_backup=rotate_backup)


__all__ = ["PlanSaveTransaction"]
