"""Next.js framework info derived from ecosystem-level detection evidence."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class NextjsFrameworkInfo:
    package_root: Path
    package_json_relpath: str | None
    app_roots: tuple[str, ...]
    pages_roots: tuple[str, ...]
    package_roots: tuple[Path, ...] = ()

    @property
    def uses_app_router(self) -> bool:
        return bool(self.app_roots)

    @property
    def uses_pages_router(self) -> bool:
        return bool(self.pages_roots)

    @property
    def resolved_package_roots(self) -> tuple[Path, ...]:
        if self.package_roots:
            return self.package_roots
        return (self.package_root,)


def _tuple_str(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(v) for v in value if isinstance(v, str))


def _tuple_paths(value: Any) -> tuple[Path, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(Path(v).resolve() for v in value if isinstance(v, (str, Path)))


def nextjs_info_from_evidence(
    evidence: dict[str, Any] | None,
    *,
    package_root: Path,
    package_json_relpath: str | None,
    package_roots: tuple[Path, ...] | list[Path] | None = None,
) -> NextjsFrameworkInfo:
    """Convert generic framework evidence into Next.js routing context."""
    evidence_dict = evidence if isinstance(evidence, dict) else {}
    marker_dirs = _tuple_str(evidence_dict.get("marker_dir_hits"))
    resolved_roots = _tuple_paths(package_roots)
    if not resolved_roots:
        resolved_roots = (package_root.resolve(),)
    return NextjsFrameworkInfo(
        package_root=package_root,
        package_json_relpath=package_json_relpath,
        app_roots=tuple(p for p in marker_dirs if p.endswith("/app") or p == "app"),
        pages_roots=tuple(p for p in marker_dirs if p.endswith("/pages") or p == "pages"),
        package_roots=resolved_roots,
    )


__all__ = ["NextjsFrameworkInfo", "nextjs_info_from_evidence"]
