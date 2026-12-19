"""Read-only helpers for TypeScript unused-check configuration.

Normalizes best-effort ``--showConfig`` output, refuses temporary locations
inside the scanned tree, and runs the external wrapper config for
reference-bearing project configs whose root file set ``--showConfig``
reports. The wrapper construction and the ``extends``-chain proof live in
``unused_wrapper``; this module keeps their public names.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from amussis.base.discovery.paths import is_within
from amussis.base.exception_sets import CommandError
from amussis.languages.typescript.detectors.unused_wrapper import (
    CONFIG_CHAIN_SAFE,
    CONFIG_CHAIN_UNRESOLVED,
    CONFIG_CHAIN_USES_CONFIG_DIR,
    build_wrapper_payload,
    inspect_config_chain,
)

__all__ = [
    "CONFIG_CHAIN_SAFE",
    "CONFIG_CHAIN_UNRESOLVED",
    "CONFIG_CHAIN_USES_CONFIG_DIR",
    "build_wrapper_payload",
    "declares_root_files",
    "ensure_external_temp_base",
    "ensure_path_outside_roots",
    "extract_references",
    "has_no_references",
    "inspect_config_chain",
    "parse_show_config",
    "run_wrapper_check",
]


def parse_show_config(shown: str | None) -> dict[str, Any] | None:
    """Parse best-effort ``--showConfig`` output into a dict, else ``None``."""
    if not isinstance(shown, str) or not shown.strip():
        return None
    try:
        parsed = json.loads(shown)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def has_no_references(effective: dict[str, Any] | None) -> bool:
    """True only when *effective* proves the config declares no references."""
    if effective is None:
        return False
    if "references" not in effective:
        return True
    references = effective["references"]
    return isinstance(references, list) and not references


def declares_root_files(effective: dict[str, Any]) -> bool:
    """True when showConfig named the project's root file set.

    A solution-style root (``files: []`` plus references) and an empty
    program both come back without ``files`` and ``include``; tsc's own
    program is the authority there, so the caller runs the original config
    instead of wrapping a file set this module would have to guess.
    """
    return "files" in effective or "include" in effective


def extract_references(
    config: Path,
    effective: dict[str, Any] | None,
    *,
    allowed_root: Path | None = None,
) -> list[Path]:
    """Resolve project-reference config paths from normalized showConfig.

    With *allowed_root*, every reference is resolved to its real path and
    must stay inside that root: a reference escaping the scanned tree is
    refused instead of followed, because the compiler it names belongs to
    an external project. Unresolvable references are refused too, since
    containment cannot be proved for them.
    """
    if not isinstance(effective, dict):
        return []
    raw = effective.get("references")
    if not isinstance(raw, list):
        return []
    root: Path | None = None
    if allowed_root is not None:
        try:
            root = Path(allowed_root).resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise CommandError(
                f"Cannot resolve TypeScript scan root {allowed_root}: {exc}"
            ) from exc
    references: list[Path] = []
    for reference in raw:
        if not isinstance(reference, dict):
            continue
        path = reference.get("path")
        if not isinstance(path, str) or not path:
            continue
        unresolved = config.parent / path
        try:
            # Strict resolution is the containment proof: a dangling link or
            # a symlink loop must fail here on every Python version instead of
            # yielding a lexical path that later becomes a project root.
            target = unresolved.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            if root is None:
                raise
            raise CommandError(
                "Cannot resolve TypeScript project reference "
                f"{unresolved} to prove it stays inside {root}: {exc}"
            ) from exc
        if root is not None and not is_within(target, root):
            raise CommandError(
                "Refusing to follow TypeScript project reference outside "
                f"the scanned tree: {target} (referenced from {config}) "
                f"is outside {root}"
            )
        candidate = target / "tsconfig.json" if target.is_dir() else target
        try:
            resolved_config = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            if root is None:
                raise
            raise CommandError(
                "Cannot resolve TypeScript project reference "
                f"{unresolved} to prove it stays inside {root}: {exc}"
            ) from exc
        if root is not None and not is_within(resolved_config, root):
            raise CommandError(
                "Refusing to follow TypeScript project reference outside "
                f"the scanned tree: {resolved_config} (referenced from "
                f"{config}) is outside {root}"
            )
        if not resolved_config.is_file():
            if root is None:
                references.append(resolved_config)
                continue
            raise CommandError(
                "Cannot resolve TypeScript project reference "
                f"{unresolved}: no config file at {resolved_config}"
            )
        references.append(resolved_config)
    return references


def _resolve_roots(roots: Sequence[Path]) -> list[Path]:
    resolved: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        try:
            path = Path(root).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if path not in seen:
            seen.add(path)
            resolved.append(path)
    return resolved


def _reject_inside(
    candidate: Path, resolved_roots: Sequence[Path], source: str
) -> None:
    for root in resolved_roots:
        if is_within(candidate, root):
            raise CommandError(
                "Refusing to write TypeScript temporary files inside the "
                f"scanned project tree: {source} resolves to {candidate} "
                f"within {root}; set TMPDIR outside the scanned tree"
            )


def ensure_path_outside_roots(
    path: Path, roots: Sequence[Path], *, what: str = "temporary path"
) -> Path:
    """Resolve *path* and refuse when it falls inside any protected root."""
    resolved = Path(path).resolve()
    _reject_inside(resolved, _resolve_roots(roots), what)
    return resolved


def _fallback_temp_dirs() -> list[tuple[str, Path]]:
    raw: list[tuple[str, str]] = []
    if os.name == "nt":
        system_root = os.environ.get("SYSTEMROOT")
        if system_root:
            raw.append(("SYSTEMROOT Temp", os.path.join(system_root, "Temp")))
        raw.extend(
            [
                ("c:\\temp", "c:\\temp"),
                ("c:\\tmp", "c:\\tmp"),
                (r"\temp", r"\temp"),
                (r"\tmp", r"\tmp"),
            ]
        )
    else:
        raw.extend(
            ("temporary fallback", name)
            for name in ("/tmp", "/var/tmp", "/usr/tmp")
        )
    try:
        raw.append(("current directory", os.getcwd()))
    except OSError:
        pass
    try:
        raw.append(("home directory", os.path.expanduser("~")))
    except (OSError, RuntimeError):
        pass
    candidates: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    for source, value in raw:
        try:
            resolved = Path(value).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved not in seen:
            seen.add(resolved)
            candidates.append((source, resolved))
    return candidates


def ensure_external_temp_base(roots: Sequence[Path]) -> Path:
    """Return a temporary base outside *roots*, refusing fail-closed."""
    resolved_roots = _resolve_roots(roots)
    env_candidates: list[tuple[str, Path]] = []
    for variable in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(variable)
        if not value:
            continue
        try:
            candidate = Path(value).resolve()
        except (OSError, RuntimeError, ValueError):
            continue
        _reject_inside(candidate, resolved_roots, variable)
        env_candidates.append((variable, candidate))
    configured = tempfile.tempdir
    if configured is not None:
        resolved = Path(configured).resolve()
        _reject_inside(resolved, resolved_roots, "tempfile.tempdir")
        return resolved
    for _, candidate in env_candidates:
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK):
            return candidate
    fallbacks = _fallback_temp_dirs()
    # ``tempfile.gettempdir()`` may probe candidate directories by creating
    # and unlinking a file. Never invoke it while any candidate it could
    # probe lies inside a protected root.
    probe_candidates = [candidate for _, candidate in fallbacks]
    probe_safe = all(
        not any(
            is_within(candidate, root) for root in resolved_roots
        )
        for candidate in probe_candidates
    )
    if probe_safe:
        try:
            base = Path(tempfile.gettempdir()).resolve()
        except (OSError, RuntimeError, ValueError):
            base = None
        if base is not None:
            _reject_inside(base, resolved_roots, "temporary directory")
            return base
    for _, candidate in fallbacks:
        if any(is_within(candidate, root) for root in resolved_roots):
            continue
        if candidate.is_dir() and os.access(candidate, os.W_OK | os.X_OK):
            return candidate
    raise CommandError(
        "Cannot resolve a temporary directory outside the scanned project tree "
        "for TypeScript checks"
    )


def run_wrapper_check(
    config: Path,
    effective: dict[str, Any],
    *,
    guard_roots: Sequence[Path],
    temp_base: Path,
    run_check: Callable[[Path, Path], Any],
) -> Any:
    """Run the unused check for *config* through a temporary wrapper config.

    The config chain is proved safe for an out-of-tree config before anything
    is written, and the wrapper is written under *temp_base*, outside every
    root in *guard_roots*. *run_check* is the compiler runner; it receives
    ``(project_dir, wrapper_path)`` and its result is returned unchanged.
    """
    chain = inspect_config_chain(config)
    if chain == CONFIG_CHAIN_USES_CONFIG_DIR:
        raise CommandError(
            f"Cannot check unused declarations in TypeScript project {config}: "
            "the config chain uses ${configDir}, which cannot be preserved "
            "from an external temporary wrapper"
        )
    if chain == CONFIG_CHAIN_UNRESOLVED:
        raise CommandError(
            f"Cannot check unused declarations in TypeScript project {config}: "
            "the extends chain could not be resolved the way TypeScript "
            "resolves it, so an external temporary wrapper cannot preserve it"
        )
    if chain != CONFIG_CHAIN_SAFE:
        raise CommandError(
            f"Cannot check unused declarations in TypeScript project {config}: "
            f"unexpected config chain verdict {chain!r}"
        )
    payload = build_wrapper_payload(config, effective)
    with tempfile.TemporaryDirectory(
        prefix="amussis-tsconfig-", dir=str(temp_base)
    ) as scratch:
        scratch_path = ensure_path_outside_roots(
            Path(scratch), guard_roots, what="temporary config directory"
        )
        wrapper = scratch_path / "tsconfig.amussis.json"
        wrapper.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return run_check(config.parent, wrapper)
