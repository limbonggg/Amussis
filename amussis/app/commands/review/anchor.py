"""Operator anchor-key helpers for blind review packets.

The anchor key is an operator-held environment secret. Prepare uses it to
stamp the blind packet's HMAC; the importer uses it to recompute that HMAC
over the exact retained packet bytes a reviewer names. Both directions read
the same variable here so there is exactly one spelling, one minimum length,
and one derivation in the pipeline.
"""

from __future__ import annotations

import hashlib
import hmac
import os

REVIEW_ANCHOR_ENV = "AMUSSIS_REVIEW_ANCHOR_KEY"


def review_anchor_key() -> bytes | None:
    """Return the operator's blind-packet HMAC key, or ``None`` when unusable.

    A key shorter than 32 characters is treated as absent: a guessable key
    would make the anchor look verified while proving nothing.
    """
    value = os.environ.get(REVIEW_ANCHOR_ENV, "")
    if len(value) < 32:
        return None
    return value.encode()


def packet_hmac_hex(data: bytes, key: bytes) -> str:
    """Return the HMAC-SHA256 of *data* under *key*, as lowercase hex."""
    return hmac.new(key, data, hashlib.sha256).hexdigest()


__all__ = ["REVIEW_ANCHOR_ENV", "packet_hmac_hex", "review_anchor_key"]
