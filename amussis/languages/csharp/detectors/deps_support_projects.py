"""Project-file discovery and reference parsing helpers for C# deps graph."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING
from xml.parsers import expat

try:
    import defusedxml.ElementTree as _element_tree

    _DEFUSED_XML = True
except ModuleNotFoundError:  # pragma: no cover
    import xml.etree.ElementTree as _element_tree  # nosec B405

    _DEFUSED_XML = False

from amussis.base.discovery.backup_rotation import (
    DocumentTooLargeError,
    read_document_bytes,
    read_document_text,
)
from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.paths import is_within
from amussis.languages.csharp.extractors import CSHARP_FILE_EXCLUSIONS

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

logger = logging.getLogger(__name__)
ET = _element_tree
_FALLBACK_WARNING_EMITTED = False


def _warn_stdlib_fallback_once() -> None:  # pragma: no cover
    """Warn once on the first parse that runs without defusedxml."""
    global _FALLBACK_WARNING_EMITTED
    if _FALLBACK_WARNING_EMITTED:
        return
    _FALLBACK_WARNING_EMITTED = True
    logger.warning(
        "defusedxml is not installed; .csproj parsing falls back to the "
        "standard-library XML parser, which does not defuse entity expansion. "
        "Install the csharp-xml extra to harden it."
    )

MAX_CSPROJ_BYTES = 4 * 1024 * 1024
MAX_PROJECT_ASSETS_BYTES = 16 * 1024 * 1024

_PROJECT_EXCLUSIONS = set(CSHARP_FILE_EXCLUSIONS) | {".git"}


class _ForbiddenXmlDeclarationError(Exception):
    """Raised when a fallback XML parse sees a DTD or entity declaration."""


_XML_ENCODING_DECL_RE = re.compile(
    r'(<\?xml\b[^>]*?)\s+encoding\s*=\s*(["\'])[^"\']*\2',
    re.IGNORECASE,
)


def _normalize_xml_payload(raw: bytes) -> bytes | str:
    """Decode UTF-32 BOM payloads and drop the stale encoding declaration.

    UTF-16 bytes are left intact: expat detects the BOM and honors the
    matching ``encoding="UTF-16"`` declaration natively. Expat cannot read
    UTF-32, so decode it and rewrite the declaration to the UTF-8 encoding
    that a Python ``str`` payload actually reaches expat as.
    """
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        try:
            text = raw.decode("utf-32")
        except UnicodeDecodeError:
            return raw
        return _XML_ENCODING_DECL_RE.sub(r'\1 encoding="utf-8"', text)
    return raw


def _validate_xml_declarations(payload: bytes | str, csproj_file: Path) -> bool:
    """Reject DTDs and entity declarations with expat's parser-level handlers."""
    parser = expat.ParserCreate()

    def _reject(*_args: object) -> None:
        raise _ForbiddenXmlDeclarationError

    parser.StartDoctypeDeclHandler = _reject
    parser.EntityDeclHandler = _reject
    parser.UnparsedEntityDeclHandler = _reject
    parser.ExternalEntityRefHandler = _reject
    try:
        parser.Parse(payload, True)
    except _ForbiddenXmlDeclarationError:
        logger.debug(
            "Skipping project file %s with a DTD or entity declaration",
            csproj_file,
        )
        return False
    except expat.ExpatError as exc:
        logger.debug("Skipping malformed project file %s: %s", csproj_file, exc)
        return False
    return True


def is_excluded_path(path: Path) -> bool:
    """True when path is under a known excluded directory."""
    return any(part in _PROJECT_EXCLUSIONS for part in path.parts)


def find_csproj_files(path: Path) -> list[Path]:
    """Find .csproj files under path, excluding build artifact directories."""
    try:
        root = path.resolve()
    except (OSError, RuntimeError) as exc:
        logger.debug("Skipping unresolvable scan root %s: %s", path, exc)
        return []

    found: list[Path] = []
    for candidate in root.rglob("*.csproj"):
        if is_excluded_path(candidate.relative_to(root)):
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            logger.debug("Skipping unresolvable project file %s: %s", candidate, exc)
            continue
        if not is_within(resolved, root) or not resolved.is_file():
            continue
        found.append(resolved)
    return sorted(found)


def _parse_csproj_root(csproj_file: Path) -> Element | None:
    """Parse a .csproj root element with size and DTD/entity hardening."""
    try:
        if csproj_file.stat().st_size > MAX_CSPROJ_BYTES:
            logger.warning(
                "Skipping oversized project file %s (limit %d bytes)",
                csproj_file,
                MAX_CSPROJ_BYTES,
            )
            return None
        raw = read_document_bytes(csproj_file, max_bytes=MAX_CSPROJ_BYTES)
    except (OSError, DocumentTooLargeError) as exc:
        logger.debug("Skipping unreadable project file %s: %s", csproj_file, exc)
        return None

    payload = _normalize_xml_payload(raw)
    if _DEFUSED_XML:
        try:
            return ET.fromstring(
                payload,
                forbid_dtd=True,
                forbid_entities=True,
                forbid_external=True,
            )
        except (ET.ParseError, ValueError) as exc:
            # DefusedXmlException (DTDForbidden/EntitiesForbidden) subclasses
            # ValueError, so entity declarations are refused without escaping.
            logger.debug(
                "Skipping unsafe or malformed project file %s: %s",
                csproj_file,
                exc,
            )
            return None

    _warn_stdlib_fallback_once()
    if not _validate_xml_declarations(payload, csproj_file):
        return None
    try:
        return ET.fromstring(payload)
    except (ET.ParseError, ValueError) as exc:
        logger.debug("Skipping malformed project file %s: %s", csproj_file, exc)
        return None


def parse_csproj_references(csproj_file: Path) -> tuple[set[Path], str | None]:
    """Parse ProjectReference includes and optional RootNamespace."""
    refs: set[Path] = set()
    root_ns: str | None = None
    root = _parse_csproj_root(csproj_file)
    if root is None:
        return refs, root_ns

    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1]
        if tag == "ProjectReference":
            include = elem.attrib.get("Include")
            if include:
                include_path = include.replace("\\", "/")
                refs.add((csproj_file.parent / include_path).resolve())
        elif tag == "RootNamespace" and elem.text and elem.text.strip():
            root_ns = elem.text.strip()
    return refs, root_ns


def resolve_project_ref_path(raw_ref: str, base_dirs: tuple[Path, ...]) -> Path | None:
    """Resolve a .csproj path against a list of base directories."""
    ref = (raw_ref or "").strip().strip('"').replace("\\", "/")
    if not ref or not ref.lower().endswith(".csproj"):
        return None

    ref_path = Path(ref)
    if ref_path.is_absolute():
        try:
            return ref_path.resolve()
        except OSError as exc:
            logger.debug(
                "Skipping unresolved absolute project reference %s: %s",
                ref_path,
                exc,
            )
            return None

    fallback: Path | None = None
    for base_dir in base_dirs:
        try:
            candidate = (base_dir / ref_path).resolve()
        except OSError as exc:
            logger.debug(
                "Skipping unresolved project reference %s under %s: %s",
                ref_path,
                base_dir,
                exc,
            )
            continue
        if candidate.exists():
            return candidate
        if fallback is None:
            fallback = candidate
    return fallback


def parse_project_assets_references(csproj_file: Path) -> set[Path]:
    """Parse project refs from obj/project.assets.json, if available."""
    assets_file = csproj_file.parent / "obj" / "project.assets.json"
    try:
        project_dir = csproj_file.parent.resolve(strict=True)
        resolved_assets = assets_file.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        logger.debug("Skipping unresolvable assets file %s: %s", assets_file, exc)
        return set()
    if not is_within(resolved_assets, project_dir):
        logger.debug(
            "Skipping assets file %s outside project directory %s",
            resolved_assets,
            project_dir,
        )
        return set()
    try:
        if resolved_assets.stat().st_size > MAX_PROJECT_ASSETS_BYTES:
            logger.warning(
                "Skipping oversized assets file %s (limit %d bytes)",
                resolved_assets,
                MAX_PROJECT_ASSETS_BYTES,
            )
            return set()
        payload = json.loads(
            read_document_text(
                resolved_assets, max_bytes=MAX_PROJECT_ASSETS_BYTES
            )
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, DocumentTooLargeError):
        return set()
    if not isinstance(payload, dict):
        return set()

    refs: set[Path] = set()
    base_dirs = (csproj_file.parent, assets_file.parent)

    libraries = payload.get("libraries")
    if isinstance(libraries, dict):
        for lib_meta in libraries.values():
            if not isinstance(lib_meta, dict):
                continue
            if str(lib_meta.get("type", "")).lower() != "project":
                continue
            for key in ("path", "msbuildProject"):
                raw_ref = lib_meta.get(key)
                if not isinstance(raw_ref, str):
                    continue
                resolved = resolve_project_ref_path(raw_ref, base_dirs)
                if resolved is not None:
                    refs.add(resolved)

    dep_groups = payload.get("projectFileDependencyGroups")
    if isinstance(dep_groups, dict):
        for deps in dep_groups.values():
            if not isinstance(deps, list):
                continue
            for dep in deps:
                if not isinstance(dep, str):
                    continue
                dep_token = dep.split(maxsplit=1)[0]
                resolved = resolve_project_ref_path(dep_token, base_dirs)
                if resolved is not None:
                    refs.add(resolved)

    refs.discard(csproj_file.resolve())
    return refs


def map_file_to_project(cs_files: list[str], projects: list[Path]) -> dict[str, Path]:
    """Assign each source file to the nearest containing .csproj directory."""
    project_dirs = sorted(
        (project.parent for project in projects),
        key=lambda directory: len(directory.parts),
        reverse=True,
    )
    mapping: dict[str, Path] = {}
    for filepath in cs_files:
        abs_file = Path(resolve_path(filepath))
        for proj_dir in project_dirs:
            try:
                abs_file.relative_to(proj_dir)
            except ValueError as exc:
                logger.debug(
                    "File %s is not under project directory %s: %s",
                    abs_file,
                    proj_dir,
                    exc,
                )
                continue
            match = next(
                (project for project in projects if project.parent == proj_dir),
                None,
            )
            if match is not None:
                mapping[str(abs_file)] = match
                break
    return mapping
