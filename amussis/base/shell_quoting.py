"""Shell-argument quoting for user-facing command strings."""

from __future__ import annotations

import shlex

__all__ = ["quote_shell_arg"]


def quote_shell_arg(value: str) -> str:
    """Quote *value* as one shell argument for an emitted command string.

    Scope: POSIX shells. The result survives ``shlex.split`` unchanged and
    executes no substitution. Emitted command strings are also tokenized by
    :func:`amussis.base.exec_resolution.split_windows_command`, which reads
    this dialect on every platform; that tokenizer is not ``cmd.exe``, and
    this function makes no claim about native Windows shell interpretation.
    """
    return shlex.quote(value)
