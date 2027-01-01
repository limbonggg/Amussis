"""Scan preflight: attestation for the cycle reset, plus the cargo warning.

A plain scan is never gated on queue contents: it refreshes findings and
defers every lifecycle tick until the cycle boundary (see
``engine/_plan/sync/post_scan.py``). The only refusal left here is an
unattested ``--force-rescan``, which ends the current cycle early.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tomllib
from pathlib import Path

from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.base.tool_execution_policy import (
    resolve_operator_tool_consent,
    tool_execution_refusal,
)
from amussis.engine.plan_ops import current_lifecycle_phase
from amussis.state_ops import (
    append_progression_event,
    build_scan_preflight_event,
)

_logger = logging.getLogger(__name__)


def _log_preflight(plan: dict | None, result: str, reason: str, queue_count: int) -> None:
    """Best-effort append of scan_preflight progression event."""
    try:
        phase = current_lifecycle_phase(plan) if isinstance(plan, dict) else None
        append_progression_event(
            build_scan_preflight_event(
                result=result, reason=reason,
                queue_count=queue_count, phase_before=phase,
                phase_after=phase,
            )
        )
    except Exception:
        _logger.warning("Failed to append scan_preflight progression event", exc_info=True)


def _is_proc_macro_manifest(manifest: Path) -> bool:
    try:
        with open(manifest, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError, ValueError):
        return False
    lib = data.get("lib")
    return isinstance(lib, dict) and lib.get("proc-macro") is True


def _scan_cargo_dir(
    current: Path,
    *,
    pruned: set[str],
    stack: list[Path],
    candidates: list[Path],
) -> None:
    try:
        entries = sorted(current.iterdir(), key=lambda p: p.name)
    except OSError:
        return
    for entry in entries:
        if entry.is_dir() and not entry.is_symlink():
            if entry.name not in pruned:
                stack.append(entry)
        elif entry.name in ("build.rs", "Cargo.toml"):
            candidates.append(entry)


def _cargo_build_candidates(root: Path) -> list[Path]:
    """Collect ``build.rs`` and ``Cargo.toml`` files under *root*."""
    pruned = {".git", "target", "node_modules", ".venv", "venv", "__pycache__"}
    candidates: list[Path] = []
    stack = [root]
    while stack:
        current = stack.pop()
        _scan_cargo_dir(current, pruned=pruned, stack=stack, candidates=candidates)
    return candidates


def _collect_cargo_build_findings(
    root: Path,
    candidates: list[Path],
    findings: list[str],
) -> None:
    """Append the build-code surfaces discovered in *candidates* and *root*."""
    for candidate in sorted(candidates):
        if candidate.name == "build.rs":
            findings.append(f"build script: {candidate}")
        elif _is_proc_macro_manifest(candidate):
            findings.append(f"proc-macro crate: {candidate}")
    for config in (root / ".cargo" / "config.toml", root / ".cargo" / "config"):
        if config.exists():
            findings.append(f"cargo config: {config}")


def _warn_cargo_build_findings(
    findings: list[str], *, executing: bool
) -> None:
    """Print the cargo surfaces and what this run will actually do with them."""
    if executing:
        print(
            colorize(
                "  ! Rust scan will compile and execute repository build code "
                "(cargo check equivalence):",
                "yellow",
            ),
            file=sys.stderr,
        )
    else:
        print(
            colorize(
                "  ! Rust build code is present but this run will not execute "
                "it; cargo phases will refuse with tool_execution_refused:",
                "yellow",
            ),
            file=sys.stderr,
        )
    for finding in findings:
        print(colorize(f"    - {finding}", "yellow"), file=sys.stderr)
    print(
        colorize(
            "  Building a trusted workspace is required before scanning it; "
            "see docs/reference/trust.md.",
            "yellow",
        ),
        file=sys.stderr,
    )


def _cargo_build_is_permitted(args: argparse.Namespace | None = None) -> bool:
    """Whether this run's operator consent allows cargo build evaluation.

    The preflight can run before the scan workflow applies consent, so it
    resolves the same operator inputs the workflow will use: an ambient
    decision (a by-language parent) wins when one exists, since that is the
    decision the child run inherits; otherwise the CLI flag on *args* is
    unioned with the operator environment, exactly like the tool gate. A
    missing ``--untrusted-project``/capability grant means the trusted
    default. An invalid operator value refuses the run later, so neither
    outcome is claimed for it here: the warning keeps the trusted wording
    only because the run itself will fail loudly before tools execute.
    """
    from amussis.base.runtime_state import current_runtime_context
    from amussis.languages.rust.tools import CARGO_BUILD_CAPABILITIES

    ambient = current_runtime_context()
    if ambient.untrusted_project is not None:
        if not ambient.untrusted_project:
            return True
        allowed = ambient.allowed_tool_capabilities
        return all(capability in allowed for capability in CARGO_BUILD_CAPABILITIES)
    untrusted_flag = getattr(args, "untrusted_project", None) if args else None
    allowed_values = (
        getattr(args, "allow_tool_execution", None) if args else None
    )
    try:
        untrusted, allowed = resolve_operator_tool_consent(
            untrusted_flag=untrusted_flag,
            allowed_values=allowed_values,
        )
    except ValueError:
        return True
    if not untrusted:
        return True
    return all(capability in allowed for capability in CARGO_BUILD_CAPABILITIES)


def warn_cargo_build_execution(
    scan_path: Path, *, args: argparse.Namespace | None = None
) -> None:
    """Warn (never gate) about the Rust build code found under *scan_path*.

    Scanning a Rust workspace runs ``cargo clippy``/``check``/``doc`` at the
    workspace root, which compiles and executes workspace ``build.rs``
    scripts and proc-macro crates — arbitrary code from the scanned tree,
    exactly like running ``cargo check`` itself. This lists the concrete
    surfaces found before any tool runs, and says which of the two things
    happens next: a trusted run executes them, while an ``--untrusted-project``
    run without the ``executes_project_build`` grant refuses those cargo
    phases with ``tool_execution_refused`` and reduced coverage. It is a
    warning, not a consent gate.
    """
    try:
        root = Path(scan_path)
        if root.is_file():
            root = root.parent
        if not root.is_dir():
            return
        findings: list[str] = []
        candidates = _cargo_build_candidates(root)
        _collect_cargo_build_findings(root, candidates, findings)
    except OSError:
        return
    if not findings:
        return
    _warn_cargo_build_findings(
        findings, executing=_cargo_build_is_permitted(args)
    )


def scan_queue_preflight(args: argparse.Namespace) -> None:
    """Validate the force-rescan attestation; a plain scan is never gated."""
    if getattr(args, "force_rescan", False):
        attest = getattr(args, "attest", None) or ""
        if not validate_attestation(attest):
            raise UsageError(
                "--force-rescan requires a non-empty --attest stating that "
                "you understand this ends the current cycle early and "
                "resets the plan-start score"
            )
        print(
            colorize(
                "  --force-rescan: ending the current cycle early and "
                "resetting plan-start scores. Queue reconciliation still runs.",
                "yellow",
            )
        )
        _log_preflight(None, "bypassed", "force-rescan with attestation", 0)
        return


__all__ = ["scan_queue_preflight", "warn_cargo_build_execution"]
