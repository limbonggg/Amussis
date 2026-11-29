"""Repo-root resolution that survives relocating this tools tree.

Every instrument in this directory needs the repository root to read the
package tree.  The obvious ``Path(__file__).resolve().parents[N]`` breaks the
moment a file moves deeper or shallower.  A wrong index does not raise: it
silently points ``PKG`` at a directory that does not exist, and an empty graph
then reads as "no violations".

Walking up to the nearest ``pyproject.toml`` costs one ``stat`` per level and
makes the instruments independent of where they live.
"""

from __future__ import annotations

from pathlib import Path

MARKER = "pyproject.toml"


def repo_root(start: Path | str | None = None) -> Path:
    """Return the nearest ancestor of ``start`` that holds a ``pyproject.toml``.

    ``start`` defaults to this file, so ``repo_root()`` is always correct for
    the caller's own location.  Raises rather than falling back to ``cwd``: a
    silent wrong root is the failure mode this function exists to remove.
    """
    here = Path(start).resolve() if start is not None else Path(__file__).resolve()
    if here.is_file():
        here = here.parent
    for candidate in (here, *here.parents):
        if (candidate / MARKER).is_file():
            return candidate
    raise RuntimeError(f"no {MARKER} above {here}: cannot locate the repository root")
