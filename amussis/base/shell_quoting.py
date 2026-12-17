"""Shell-argument quoting for user-facing command strings."""

from __future__ import annotations

import shlex

__all__ = ["quote_shell_arg"]


def quote_shell_arg(value: str) -> str:
    """Quote *value* as one shell argument for an emitted command string.

    Scope: on POSIX the result survives ``shlex.split`` unchanged and executes
    no substitution; on Windows this POSIX-only quoting is explicitly gated
    out of native ``cmd.exe`` interpretation (the repository's
    ``split_windows_command`` tokenizer reads the same dialect instead).
    """
    return shlex.quote(value)
