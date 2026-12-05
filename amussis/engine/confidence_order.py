"""Confidence rank shared by ranking, policy, and plan rendering.

Lives at the engine root, not in ``engine.planning``: the private queue
package must not depend on its public consumer for one constant.
"""

from __future__ import annotations

CONFIDENCE_ORDER = {"high": 0, "medium": 1, "low": 2}

__all__ = ["CONFIDENCE_ORDER"]
