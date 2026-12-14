"""Git-worktree ancestor probe for source discovery.

Split out of :mod:`amussis.base.discovery.source`: this answers only
whether a ``.git`` entry exists above a path. When git runs, git itself
remains the authority for the gitignore classification in ``source``.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["_has_git_ancestor"]


def _has_git_ancestor(path: Path) -> bool:
    """True when *path* sits inside a tree carrying a ``.git`` entry.

    This is only an optimisation guard that keeps the git subprocess off
    the (very common) non-repository case; git itself remains the
    authority whenever it runs. ``GIT_DIR``/``GIT_WORK_TREE`` can point
    git at a worktree with no ``.git`` entry above *path*, so their
    presence always defers to git.
    """
    if os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE"):
        return True
    # Resolve first, mirroring git canonicalising its cwd: an external
    # symlink to a repo subdirectory has no ``.git`` above its lexical
    # path, but its resolved ancestors include the worktree root.
    try:
        candidate = path.resolve()
    except (OSError, RuntimeError):
        candidate = Path(os.path.abspath(str(path)))
    while True:
        if os.path.lexists(os.path.join(str(candidate), ".git")):
            return True
        if candidate.parent == candidate:
            return False
        candidate = candidate.parent
