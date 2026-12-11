"""Skill-document version stamp.

``docs/SKILL.md`` is the single skill document Amussis ships: agents read or
copy it themselves, so this module only carries the document's version stamp
and the regex that reads it back out of the document text.
"""

from __future__ import annotations

import re

SKILL_VERSION = 32

SKILL_VERSION_RE = re.compile(r"<!--\s*amussis-skill-version:\s*(\d+)\s*-->")

__all__ = ["SKILL_VERSION", "SKILL_VERSION_RE"]
