"""Assessment-import mode vocabulary shared by every permission check.

A mode decides whether an imported assessment may move durable scores or
queue state. One leaf module outside the private state/plan/queue packages
means a new trusted mode (or a rename) lands in one place without becoming a
new facade bypass.
"""

from __future__ import annotations

TRUSTED_ASSESSMENT_MODES = frozenset(
    {"trusted_internal", "attested_external", "operator_attested"}
)
"""Import modes whose assessment updates durable state."""

REAL_REVIEW_MODES = frozenset(
    {"holistic", "per_file", "trusted_internal", "attested_external", "operator_attested"}
)
"""Audit modes that count as a genuine review completing."""


__all__ = ["REAL_REVIEW_MODES", "TRUSTED_ASSESSMENT_MODES"]
