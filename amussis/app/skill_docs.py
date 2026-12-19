"""Skill-document version stamp.

``docs/SKILL.md`` is the single skill document Amussis ships: agents read or
copy it themselves, so this module only carries the document's version stamp
and the regex that reads it back out of the document text.

Version lineage: ``SKILL_VERSION`` was reset to ``1`` for the 0.1.2 public
baseline (the pre-release development counter ended at 53) and advances to
``3``: ``2`` carried the metadata and install-prerequisite update, and ``3``
drops the stale package-index wording. From 0.1.2 onward it
increments monotonically. An installed copy stamped above the bundled version
-- including any pre-0.1.2 development stamp -- is treated as newer by
``amussis skill install`` and requires an explicit ``--force`` to move onto the
current line.
"""

from __future__ import annotations

import re

SKILL_VERSION = 3

SKILL_VERSION_RE = re.compile(r"<!--\s*amussis-skill-version:\s*(\d+)\s*-->")

__all__ = ["SKILL_VERSION", "SKILL_VERSION_RE"]
