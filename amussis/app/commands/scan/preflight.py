"""Scan preflight: attestation for the cycle reset, plus the cargo warning.

A plain scan is never gated on queue contents: it refreshes findings and
defers every lifecycle tick until the cycle boundary (see
``engine/_plan/sync/post_scan.py``). The only refusal left here is an
unattested ``--force-rescan``, which ends the current cycle early.
"""

from __future__ import annotations

import argparse
import logging
import sys
import tomllib
from pathlib import Path

from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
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


def _warn_cargo_build_findings(findings: list[str]) -> None:
    print(
        colorize(
            "  ! Rust scan will compile and execute repository build code "
            "(cargo check equivalence):",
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


def warn_cargo_build_execution(scan_path: Path) -> None:
    """Warn (never gate) when a Rust scan will execute repo build code.

    Scanning a Rust workspace runs ``cargo clippy``/``check``/``doc`` at the
    workspace root, which compiles and executes workspace ``build.rs``
    scripts and proc-macro crates — arbitrary code from the scanned tree,
    exactly like running ``cargo check`` itself. This lists the concrete
    surfaces found under *scan_path* before any tool runs, so a plain
    ``amussis scan`` on an untrusted clone is never silent about it. A
    consent gate is deferred to the owner decision; until then this
    is a warning, not a gate.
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
    _warn_cargo_build_findings(findings)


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
