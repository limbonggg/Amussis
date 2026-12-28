"""Shared helpers for review investigation batch construction."""

from __future__ import annotations

from pathlib import Path

from amussis.intelligence.review._context.models import HolisticContext

_EXTENSIONLESS_FILENAMES = {
    "makefile",
    "dockerfile",
    "readme",
    "license",
    "build",
    "workspace",
}


def _normalize_file_path(value: object) -> str | None:
    """Normalize/validate candidate file paths for batch payloads."""
    if not isinstance(value, str):
        return None
    text = value.strip().strip(",\'\"")
    if not text or text in {".", ".."}:
        return None
    if text.endswith("/"):
        return None

    basename = Path(text).name
    if not basename:
        return None
    if "." not in basename and basename.lower() not in _EXTENSIONLESS_FILENAMES:
        return None
    return text


def _append_unique_file(
    out: list[str], seen: set[str], fpath: str | None, max_files: int | None
) -> bool:
    if not fpath or fpath in seen:
        return False
    seen.add(fpath)
    out.append(fpath)
    return max_files is not None and len(out) >= max_files


def _collect_unique_files(
    sources: list[list[dict]],
    key: str = "file",
    *,
    max_files: int | None = None,
) -> list[str]:
    """Collect unique file paths from multiple source lists."""
    seen: set[str] = set()
    out: list[str] = []
    for src in sources:
        for item in src:
            fpath = _normalize_file_path(item.get(key, ""))
            if _append_unique_file(out, seen, fpath, max_files):
                return out
    return out


def _collect_files_from_batches(
    batches: list[dict],
    *,
    max_files: int | None = None,
) -> list[str]:
    """Collect unique file paths across batch payloads (preserving order)."""
    seen: set[str] = set()
    out: list[str] = []
    for batch in batches:
        for filepath in batch.get("files_to_read", []):
            normalized = _normalize_file_path(filepath)
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            out.append(normalized)
            if max_files is not None and len(out) >= max_files:
                return out
    return out


def _normalized_directory(directory: object) -> str | None:
    if not isinstance(directory, str) or not directory.strip():
        return None
    dir_key = directory.strip()
    if dir_key in {".", "./"}:
        return "."
    return f"{dir_key.rstrip('/')}/"


def _profile_filepath(normalized_dir: str, filename: object) -> str | None:
    if not isinstance(filename, str) or not filename:
        return None
    if normalized_dir == ".":
        return filename
    return f"{normalized_dir.rstrip('/')}/{filename}"


def _append_representative(
    out: list[str], seen: set[str], filepath: str, max_files: int
) -> bool:
    normalized = _normalize_file_path(filepath)
    if not normalized or normalized in seen:
        return False
    seen.add(normalized)
    out.append(normalized)
    return len(out) >= max_files


def _representative_files_for_directory(
    ctx: HolisticContext,
    directory: str,
    *,
    max_files: int = 3,
) -> list[str]:
    """Map a directory-level signal to representative file paths."""
    normalized_dir = _normalized_directory(directory)
    if normalized_dir is None:
        return []

    profiles = ctx.structure.get("directory_profiles", {})
    profile = profiles.get(normalized_dir)
    if not isinstance(profile, dict):
        return []

    out: list[str] = []
    seen: set[str] = set()
    for filename in profile.get("files", []):
        filepath = _profile_filepath(normalized_dir, filename)
        if filepath is None:
            continue
        if _append_representative(out, seen, filepath, max_files):
            break
    return out


def _ensure_holistic_context(holistic_ctx: HolisticContext | dict) -> HolisticContext:
    """Coerce raw dict payloads into a ``HolisticContext`` model."""
    if isinstance(holistic_ctx, HolisticContext):
        return holistic_ctx
    return HolisticContext.from_raw(holistic_ctx)


__all__ = [
    "_collect_files_from_batches",
    "_collect_unique_files",
    "_ensure_holistic_context",
    "_normalize_file_path",
    "_representative_files_for_directory",
]
