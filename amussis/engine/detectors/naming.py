"""Naming consistency analysis: flag directories with mixed filename conventions."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from amussis.base.discovery.file_paths import rel_to_project


def _classify_convention(filename: str) -> str | None:
    """Classify a filename (without extension) into a naming convention."""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    if not stem:
        return None

    if "-" in stem and stem == stem.lower():
        return "kebab-case"
    if stem[0].isupper() and "-" not in stem:
        return "PascalCase"
    if stem[0].islower() and any(c.isupper() for c in stem) and "-" not in stem:
        return "camelCase"
    if "_" in stem and stem == stem.lower():
        return "snake_case"
    if stem.islower() and "-" not in stem:
        return "flat_lower"
    return None


def detect_naming_inconsistencies(
    path: Path,
    file_finder,
    skip_names: set[str] | None = None,
    skip_dirs: set[str] | None = None,
) -> tuple[list[dict], int]:
    """Find directories where minority naming convention is significant.

    Thresholds: minority must have >= 5 files (absolute) and >= 15% of total (proportional).
    """
    all_skip_names = skip_names or set()
    all_skip_dirs = skip_dirs or set()
    files = file_finder(path)

    dir_files: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

    for filepath in files:
        p = Path(filepath)
        dirname = str(p.parent)
        # ``filepath`` is a discovery key (project-root-relative), so its parent
        # must be anchored at the project root, not at the process CWD.
        rdir = rel_to_project(dirname)
        filename = p.name

        if filename in all_skip_names:
            continue
        if rdir in all_skip_dirs:
            continue

        convention = _classify_convention(filename)
        if convention:
            dir_files[dirname][convention].append(filename)

    entries = []
    for dirname, conventions in dir_files.items():
        if len(conventions) < 2:
            continue

        # Ties on count used to be resolved by dict insertion order, which made
        # *which* convention is declared the majority — and therefore which one
        # is reported as the minority — depend on file discovery order. Break
        # the tie on the convention name.
        sorted_conventions = sorted(
            conventions.items(), key=lambda x: (-len(x[1]), x[0])
        )
        majority_name, majority_files = sorted_conventions[0]
        total = sum(len(fs) for fs in conventions.values())

        for conv_name, conv_files in sorted_conventions[1:]:
            if len(conv_files) < 5:
                continue
            if len(conv_files) / total < 0.15:
                continue

            entries.append(
                {
                    "directory": rel_to_project(dirname),
                    "majority": majority_name,
                    "majority_count": len(majority_files),
                    "minority": conv_name,
                    "minority_count": len(conv_files),
                    "total_files": total,
                    # Sort before truncating: ``conv_files`` follows file
                    # discovery order, so slicing first made *which* ten
                    # outliers are reported depend on that order.
                    "outliers": sorted(conv_files)[:10],
                }
            )

    # ``-minority_count`` alone is not total: equal-sized minorities tie and
    # the tie follows directory discovery order. Break it on the identity of
    # the finding.
    return sorted(
        entries,
        key=lambda e: (-e["minority_count"], e["directory"], e["minority"]),
    ), len(dir_files)


__all__ = ["detect_naming_inconsistencies"]
