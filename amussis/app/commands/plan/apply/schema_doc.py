"""`plan schema`: print the `plan apply` payload contract as JSON."""

from __future__ import annotations

import argparse

from amussis.base.output.emit import emit_document


def cmd_plan_schema(args: argparse.Namespace) -> None:
    """Emit the engine-owned apply-payload schema document to stdout."""
    # Call-time facade import, per invocation (see dispatch.py).
    from amussis.engine.plan_ops import payload_schema_document

    emit_document(payload_schema_document())


__all__ = ["cmd_plan_schema"]
