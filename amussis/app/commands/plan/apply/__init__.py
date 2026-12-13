"""Apply capability entrypoints for `plan apply` and `plan schema`.

Lazy in the ``plan`` package's own idiom: importing this package must not
pull the dispatch/schema modules (and through them the engine apply
surface) into every ``plan`` invocation.
"""

from __future__ import annotations

import argparse


def cmd_plan_apply(args: argparse.Namespace) -> None:
    """Dispatch to the ``plan apply`` implementation."""
    from .dispatch import cmd_plan_apply as _cmd_plan_apply

    _cmd_plan_apply(args)


def cmd_plan_schema(args: argparse.Namespace) -> None:
    """Dispatch to the ``plan schema`` implementation."""
    from .schema_doc import cmd_plan_schema as _cmd_plan_schema

    _cmd_plan_schema(args)


__all__ = ["cmd_plan_apply", "cmd_plan_schema"]
