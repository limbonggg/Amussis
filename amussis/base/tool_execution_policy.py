"""Operator consent policy for project-code-executing external tools.

A scan normally runs the external tools its detectors declare. Those
tools execute with the scanned tree as working directory, and some of
them compile the project, load code the project installed, interpret
project configuration that can itself load code, fetch from a registry,
or wrap a command chosen by configuration. ``--untrusted-project``
turns that ambient trust into an explicit operator decision: in that
mode a tool runs only when every capability it declares has been
allowed by the operator for this invocation, either with the repeatable
``--allow-tool-execution <capability>`` flag or with the
``AMUSSIS_ALLOW_TOOL_EXECUTION`` environment variable. The scanned
repository's own configuration is never consulted here: consent values
come only from the operator's invocation environment (CLI arguments and
process environment), so a cloned tree cannot grant itself execution.

Capability vocabulary (the complete, closed set):

- ``reads_project_config``: the tool interprets dynamic project
  configuration (for example a linter config file, a ``mix.exs``, a
  ``.luacheckrc`` or an ESLint flat config) that can steer or load code,
  even before any compile/build step.
- ``executes_project_tool``: the tool binary is project-installed code
  (``node_modules/.bin/*``, an ``npx --no-install`` local resolution, or
  plugins a project config loads from the tree), executed as trusted
  code by the fact of being run.
- ``executes_project_build``: the invocation compiles/builds project
  code (Cargo build scripts and proc macros, ``dotnet build`` and
  MSBuild evaluation, ``zig build``, compilers running project macros
  or plugins) and therefore executes code the project contains.
- ``network``: the invocation fetches from a registry (a pinned
  ``npx --yes <pkg>@<version>`` install fallback, dependency downloads
  a build performs).
- ``cli``: the invocation wraps a command-line program whose argv is
  chosen by configuration rather than fixed by a built-in descriptor
  (the C# Roslyn command template). Allowing ``cli`` is the operator
  consenting to spawn that configured wrapper.

An empty capability tuple is an explicit declaration that a tool is
inert for these purposes: a fixed binary outside the tree that only
parses source with data-only configuration. Absent (``None``) or
invalid declarations are not inert; the gate refuses them in
untrusted mode and leaves trusted (default) behaviour untouched.

The established decision lives on ``RuntimeContext``
(``untrusted_project`` / ``allowed_tool_capabilities``); this module
only validates operator input and answers the gate question. It reads
no files and no repository configuration.
"""

from __future__ import annotations

import os

from collections.abc import Iterable, Mapping
from typing import Any

from amussis.base.runtime_state import RuntimeContext, resolve_runtime_context

__all__ = [
    "ALLOW_TOOL_EXECUTION_ENV",
    "CLI",
    "EXECUTES_PROJECT_BUILD",
    "EXECUTES_PROJECT_TOOL",
    "KNOWN_TOOL_CAPABILITIES",
    "NETWORK",
    "READS_PROJECT_CONFIG",
    "TOOL_EXECUTION_REFUSED_KIND",
    "UNTRUSTED_PROJECT_ENV",
    "apply_operator_tool_consent",
    "parse_allow_tool_execution_env",
    "parse_allow_tool_execution_values",
    "parse_untrusted_project_env",
    "resolve_operator_tool_consent",
    "tool_execution_refusal",
    "validate_tool_capabilities",
]

READS_PROJECT_CONFIG = "reads_project_config"
EXECUTES_PROJECT_TOOL = "executes_project_tool"
EXECUTES_PROJECT_BUILD = "executes_project_build"
NETWORK = "network"
CLI = "cli"

KNOWN_TOOL_CAPABILITIES: frozenset[str] = frozenset(
    {
        READS_PROJECT_CONFIG,
        EXECUTES_PROJECT_TOOL,
        EXECUTES_PROJECT_BUILD,
        NETWORK,
        CLI,
    }
)

#: ``error_kind``/coverage ``reason`` token for a consent refusal.
TOOL_EXECUTION_REFUSED_KIND = "tool_execution_refused"

UNTRUSTED_PROJECT_ENV = "AMUSSIS_UNTRUSTED_PROJECT"
ALLOW_TOOL_EXECUTION_ENV = "AMUSSIS_ALLOW_TOOL_EXECUTION"


def _known_list() -> str:
    return ", ".join(sorted(KNOWN_TOOL_CAPABILITIES))


def validate_tool_capabilities(value: Any) -> tuple[str, ...] | None:
    """Return *value* as a capability tuple, or ``None`` when invalid.

    Valid means a non-string iterable whose every item is a known
    capability string. An empty iterable is valid (explicit inert
    declaration). ``None``, a bare string, non-iterables, non-string
    items and unknown capability names are all invalid.
    """
    if value is None or isinstance(value, (str, bytes)):
        return None
    if not isinstance(value, (list, tuple, set, frozenset)):
        return None
    validated: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or item not in KNOWN_TOOL_CAPABILITIES:
            return None
        if item not in seen:
            seen.add(item)
            validated.append(item)
    return tuple(validated)


def parse_allow_tool_execution_values(
    values: Iterable[str] | str | None,
) -> frozenset[str]:
    """Validate operator ``--allow-tool-execution`` values exactly.

    Raises ``ValueError`` naming the offending value and the known
    capability set; unknown capabilities are never silently dropped.
    """
    if values is None:
        return frozenset()
    items: Iterable[str] = (values,) if isinstance(values, str) else values
    allowed: set[str] = set()
    for raw in items:
        value = raw.strip() if isinstance(raw, str) else raw
        if not isinstance(value, str) or value not in KNOWN_TOOL_CAPABILITIES:
            raise ValueError(
                f"unknown tool-execution capability {raw!r} for "
                f"--allow-tool-execution (expected one of: {_known_list()})"
            )
        allowed.add(value)
    return frozenset(allowed)


def parse_allow_tool_execution_env(raw: str | None) -> frozenset[str]:
    """Validate the comma-separated ``AMUSSIS_ALLOW_TOOL_EXECUTION`` value."""
    if raw is None or not raw.strip():
        return frozenset()
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    try:
        return parse_allow_tool_execution_values(parts)
    except ValueError as exc:
        raise ValueError(
            f"{ALLOW_TOOL_EXECUTION_ENV}: {exc}"
        ) from exc


def parse_untrusted_project_env(raw: str | None) -> bool:
    """Parse ``AMUSSIS_UNTRUSTED_PROJECT``; only 1/0/true/false are exact."""
    if raw is None:
        return False
    value = raw.strip().lower()
    if value in ("", "0", "false"):
        return False
    if value in ("1", "true"):
        return True
    raise ValueError(
        f"{UNTRUSTED_PROJECT_ENV} must be 1, 0, true or false, got {raw!r}"
    )


def resolve_operator_tool_consent(
    *,
    untrusted_flag: bool | None = None,
    allowed_values: Iterable[str] | str | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[bool, frozenset[str]]:
    """Resolve ``(untrusted, allowed)`` from operator CLI/env inputs only.

    The CLI flag and the environment are unioned: either source may
    turn untrusted mode on or grant a capability. Both sources are
    validated even when untrusted mode ends up off, so a mistyped
    capability fails loudly instead of being ignored until the day it
    matters. Repository configuration is deliberately not a source.
    """
    source = os.environ if env is None else env
    # Parse the env value unconditionally (no short-circuit): an invalid
    # operator env must fail loudly even when the CLI flag already
    # turned untrusted mode on.
    env_untrusted = parse_untrusted_project_env(source.get(UNTRUSTED_PROJECT_ENV))
    untrusted = bool(untrusted_flag) or env_untrusted
    allowed = parse_allow_tool_execution_values(allowed_values) | (
        parse_allow_tool_execution_env(source.get(ALLOW_TOOL_EXECUTION_ENV))
    )
    return untrusted, allowed


def apply_operator_tool_consent(
    runtime: RuntimeContext,
    *,
    untrusted_flag: bool | None = None,
    allowed_values: Iterable[str] | str | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Establish the operator consent decision on *runtime*."""
    untrusted, allowed = resolve_operator_tool_consent(
        untrusted_flag=untrusted_flag,
        allowed_values=allowed_values,
        env=env,
    )
    runtime.untrusted_project = untrusted
    runtime.allowed_tool_capabilities = allowed


def tool_execution_refusal(
    capabilities: Any,
    *,
    runtime: RuntimeContext | None = None,
) -> str | None:
    """Return the refusal message when *capabilities* may not run, else None.

    Trusted mode (the default, including "not established yet" for
    direct callers that never went through a command runtime) always
    returns ``None`` so existing behaviour is unchanged. In untrusted
    mode an absent/invalid declaration refuses, as does any declared
    capability the operator did not allow; the message names the exact
    ``--allow-tool-execution <capability>`` flag(s) that would allow it.
    """
    context = resolve_runtime_context(runtime)
    if not context.untrusted_project:
        return None
    validated = validate_tool_capabilities(capabilities)
    if validated is None:
        return (
            "tool execution refused in --untrusted-project mode: this tool "
            "has no valid capability declaration (known capabilities: "
            f"{_known_list()}); the tool was not run"
        )
    allowed = context.allowed_tool_capabilities or frozenset()
    missing = [capability for capability in validated if capability not in allowed]
    if not missing:
        return None
    flags = " ".join(f"--allow-tool-execution {capability}" for capability in missing)
    return (
        "tool execution refused in --untrusted-project mode: this tool "
        f"requires allowed capabilities ({', '.join(missing)}); rerun with "
        f"{flags} to allow it; the tool was not run"
    )
