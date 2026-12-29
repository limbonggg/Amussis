"""Pure-stdlib LCOV and Cobertura XML test-coverage report ingestion."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import stat
from typing import Any
import xml.etree.ElementTree as _stdlib_et

_defused_et: Any = None
try:
    from defusedxml import ElementTree as _defused_et_mod  # type: ignore[import-not-found]
    _defused_et = _defused_et_mod
except ImportError:  # pragma: no cover - stdlib fallback
    _defused_et = None

MAX_COVERAGE_REPORT_BYTES = 32 * 1024 * 1024  # 32 MiB safety cap
MAX_COBERTURA_SOURCES = 32

_XML_ENTITY_DECL_RE = re.compile(r"<!\s*ENTITY\b", re.IGNORECASE)
_XML_DOCTYPE_SUBSET_RE = re.compile(r"<!\s*DOCTYPE\b[^>]*\[", re.IGNORECASE)
_XML_DOCTYPE_DECL_RE = re.compile(r"<!\s*DOCTYPE\b[^>]*>", re.IGNORECASE)
_XML_ALLOWED_COBERTURA_DTD_RE = re.compile(
    r"""^<!\s*DOCTYPE\s+coverage\s+SYSTEM\s+(?:"[^"<>\[\]]+"|'[^'<>\[\]]+')\s*>$""",
    re.IGNORECASE,
)
_LCOV_PREFIXES = (
    "TN:", "SF:", "FN:", "FNDA:", "FNF:", "FNH:",
    "BRDA:", "BRF:", "BRH:", "DA:", "LF:", "LH:",
)


class CoverageReportError(ValueError):
    """Raised when a coverage report file cannot be read or parsed safely."""


@dataclass(frozen=True)
class FileCoverageMetrics:
    """Measured line-coverage metrics for a single project-relative source file."""

    lines_found: int
    lines_hit: int
    line_rate: float

    @property
    def is_covered(self) -> bool:
        """Return True when real execution coverage hit at least one line."""
        return self.lines_hit > 0 or self.line_rate > 0.0


def _clamp_rate(value: float) -> float:
    return max(0.0, min(1.0, value))


def _parse_nonneg_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        parsed = int(raw.strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def _parse_rate(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        parsed = float(raw.strip())
    except ValueError:
        return None
    return _clamp_rate(parsed) if math.isfinite(parsed) else None


def _rel_if_inside(candidate: Path, root: Path) -> str | None:
    try:
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            return None
        rel = resolved.relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None
    return None if rel in ("", ".") else rel


def _clean_report_path_text(raw_path: str) -> str | None:
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned:
        return None
    return cleaned


def _path_exists(root: Path, rel_path: str) -> bool:
    try:
        return (root / rel_path).exists()
    except OSError:
        return False


def _find_existing_source_path(
    raw_obj: Path,
    root: Path,
    sources: Sequence[str],
) -> str | None:
    for src in sources:
        src_clean = _clean_report_path_text(src)
        if src_clean is None:
            continue
        src_obj = Path(src_clean)
        base = src_obj if src_obj.is_absolute() else (root / src_obj)
        alt_rel = _rel_if_inside(base / raw_obj, root)
        if alt_rel is not None and _path_exists(root, alt_rel):
            return alt_rel
    return None


def _normalize_report_path(
    raw_path: str,
    project_root: Path,
    sources: Sequence[str] = (),
) -> str | None:
    """Resolve *raw_path* safely inside *project_root* as a POSIX relative path."""
    cleaned = _clean_report_path_text(raw_path)
    if cleaned is None:
        return None
    root = project_root.resolve()
    raw_obj = Path(cleaned)
    if raw_obj.is_absolute():
        return _rel_if_inside(raw_obj, root)

    direct_rel = _rel_if_inside(root / raw_obj, root)
    direct_exists = direct_rel is not None and _path_exists(root, direct_rel)
    if sources and not direct_exists:
        alt_rel = _find_existing_source_path(raw_obj, root, sources)
        if alt_rel is not None:
            return alt_rel
    return direct_rel


def _merge_metrics(
    existing: FileCoverageMetrics | None,
    incoming: FileCoverageMetrics,
) -> FileCoverageMetrics:
    if existing is None:
        return incoming
    found = max(existing.lines_found, incoming.lines_found)
    hit = max(existing.lines_hit, incoming.lines_hit)
    if found > 0:
        hit = min(hit, found)
        rate = _clamp_rate(hit / found)
    else:
        rate = max(existing.line_rate, incoming.line_rate)
    return FileCoverageMetrics(lines_found=found, lines_hit=hit, line_rate=rate)


def _lcov_da_counts(
    lf_val: int | None,
    lh_val: int | None,
    da_hits: dict[int, int],
) -> tuple[int, int]:
    found = lf_val if lf_val is not None else len(da_hits)
    if lh_val is not None:
        hit = lh_val
    else:
        hit = sum(1 for count in da_hits.values() if count > 0)
    return found, (min(hit, found) if found > 0 else hit)


def _lcov_found_and_hit(
    lf_val: int | None,
    lh_val: int | None,
    da_hits: dict[int, int],
) -> tuple[int, int]:
    if lf_val is not None and lh_val is not None:
        hit = min(lh_val, lf_val) if lf_val > 0 else lh_val
        return lf_val, hit
    if da_hits:
        return _lcov_da_counts(lf_val, lh_val, da_hits)
    return lf_val or 0, lh_val or 0


def _lcov_metrics(
    lf_val: int | None,
    lh_val: int | None,
    da_hits: dict[int, int],
) -> FileCoverageMetrics:
    found, hit = _lcov_found_and_hit(lf_val, lh_val, da_hits)
    rate = _clamp_rate(hit / found) if found > 0 else 0.0
    return FileCoverageMetrics(found, hit, rate)


def parse_lcov(text: str, project_root: Path) -> dict[str, FileCoverageMetrics]:
    """Parse LCOV ``lcov.info`` text into project-relative coverage metrics."""
    if len(text.encode("utf-8")) > MAX_COVERAGE_REPORT_BYTES:
        raise CoverageReportError(
            f"Coverage LCOV report exceeds maximum allowed size of {MAX_COVERAGE_REPORT_BYTES} bytes"
        )
    root = Path(project_root).resolve()
    results: dict[str, FileCoverageMetrics] = {}
    current_sf: str | None = None
    lf_val: int | None = None
    lh_val: int | None = None
    da_hits: dict[int, int] = {}
    saw_lcov_token = False

    def _flush() -> None:
        nonlocal current_sf, lf_val, lh_val, da_hits
        if current_sf is None:
            return
        rel_path = _normalize_report_path(current_sf, root)
        if rel_path is not None:
            results[rel_path] = _merge_metrics(
                results.get(rel_path), _lcov_metrics(lf_val, lh_val, da_hits)
            )
        current_sf, lf_val, lh_val, da_hits = None, None, None, {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == "end_of_record":
            saw_lcov_token = True
            _flush()
        elif line.startswith("SF:"):
            saw_lcov_token = True
            _flush()
            current_sf = line[3:].strip()
        elif line.startswith("LF:"):
            saw_lcov_token = True
            if (parsed := _parse_nonneg_int(line[3:])) is not None:
                lf_val = parsed
        elif line.startswith("LH:"):
            saw_lcov_token = True
            if (parsed := _parse_nonneg_int(line[3:])) is not None:
                lh_val = parsed
        elif line.startswith("DA:"):
            saw_lcov_token = True
            parts = line[3:].split(",")
            if len(parts) >= 2:
                line_no, hits = _parse_nonneg_int(parts[0]), _parse_nonneg_int(parts[1])
                if line_no is not None and hits is not None:
                    da_hits[line_no] = max(da_hits.get(line_no, 0), hits)
        elif line.startswith(_LCOV_PREFIXES):
            saw_lcov_token = True

    _flush()
    if not saw_lcov_token:
        raise CoverageReportError("Unrecognized coverage report format (expected LCOV or Cobertura XML)")
    return results


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _validate_xml_declarations(text: str) -> None:
    """Reject XML ENTITY declarations and internal/non-standard DOCTYPE subsets."""
    if _XML_ENTITY_DECL_RE.search(text) or _XML_DOCTYPE_SUBSET_RE.search(text):
        raise CoverageReportError("XML DOCTYPE/ENTITY declarations are forbidden in coverage reports")
    for match in _XML_DOCTYPE_DECL_RE.finditer(text):
        if not _XML_ALLOWED_COBERTURA_DTD_RE.fullmatch(match.group(0)):
            raise CoverageReportError("XML DOCTYPE/ENTITY declarations are forbidden in coverage reports")


def _parse_line_element(line_elem: Any) -> tuple[int, int] | None:
    line_no = _parse_nonneg_int(line_elem.attrib.get("number"))
    hits = _parse_nonneg_int(line_elem.attrib.get("hits"))
    if line_no is None or hits is None:
        return None
    return line_no, hits


def _iter_nested_line_elements(lines_elem: Any) -> Iterator[Any]:
    for line_elem in lines_elem:
        if _local_tag(line_elem.tag) == "line":
            yield line_elem


def _iter_class_line_elements(class_elem: Any) -> Iterator[Any]:
    for child in class_elem:
        tag = _local_tag(child.tag)
        if tag == "lines":
            yield from _iter_nested_line_elements(child)
        elif tag == "line":
            yield child


def _extract_class_lines(class_elem: Any) -> list[tuple[int, int]]:
    """Collect direct ``<lines>/<line>`` entries without recursing into nested ``<class>`` subtrees."""
    class_lines: list[tuple[int, int]] = []
    for line_elem in _iter_class_line_elements(class_elem):
        parsed = _parse_line_element(line_elem)
        if parsed is not None:
            class_lines.append(parsed)
    return class_lines


def _parse_cobertura_root(text: str) -> Any:
    parser = _defused_et if _defused_et is not None else _stdlib_et
    try:
        return parser.fromstring(text)
    except Exception as exc:  # noqa: BLE001 - normalize stdlib & defusedxml parse errors
        raise CoverageReportError(f"Failed to parse Cobertura XML: {exc}") from exc


def _validate_cobertura_root(root_elem: Any) -> None:
    root_tag = _local_tag(root_elem.tag)
    if root_tag != "coverage":
        raise CoverageReportError(
            f"Expected Cobertura <coverage> root element, got <{root_tag}>"
        )


def _cobertura_sources(root_elem: Any) -> list[str]:
    seen_sources: set[str] = set()
    sources: list[str] = []
    for elem in root_elem.iter():
        if _local_tag(elem.tag) != "source" or not elem.text:
            continue
        src_text = elem.text.strip()
        if not src_text or src_text in seen_sources:
            continue
        seen_sources.add(src_text)
        sources.append(src_text)
        if len(sources) >= MAX_COBERTURA_SOURCES:
            break
    return sources


def _merge_class_lines(
    line_hits_by_file: dict[str, dict[int, int]],
    rel_path: str,
    class_lines: list[tuple[int, int]],
) -> None:
    file_lines = line_hits_by_file.setdefault(rel_path, {})
    for line_no, hits in class_lines:
        file_lines[line_no] = max(file_lines.get(line_no, 0), hits)


def _record_class_coverage(
    elem: Any,
    root: Path,
    sources: Sequence[str],
    line_hits_by_file: dict[str, dict[int, int]],
    summary_rate_by_file: dict[str, float],
) -> None:
    raw_filename = elem.attrib.get("filename", "").strip()
    if not raw_filename:
        return
    rel_path = _normalize_report_path(raw_filename, root, sources=sources)
    if rel_path is None:
        return
    class_lines = _extract_class_lines(elem)
    if class_lines:
        _merge_class_lines(line_hits_by_file, rel_path, class_lines)
        return
    rate = _parse_rate(elem.attrib.get("line-rate"))
    if rate is not None:
        summary_rate_by_file[rel_path] = max(summary_rate_by_file.get(rel_path, 0.0), rate)


def _collect_cobertura_coverage(
    root_elem: Any,
    root: Path,
    sources: Sequence[str],
) -> tuple[dict[str, dict[int, int]], dict[str, float]]:
    line_hits_by_file: dict[str, dict[int, int]] = {}
    summary_rate_by_file: dict[str, float] = {}
    for elem in root_elem.iter():
        if _local_tag(elem.tag) == "class":
            _record_class_coverage(
                elem, root, sources, line_hits_by_file, summary_rate_by_file
            )
    return line_hits_by_file, summary_rate_by_file


def _coverage_metrics_from_line_hits(file_lines: dict[int, int]) -> FileCoverageMetrics:
    found = len(file_lines)
    hit = sum(1 for count in file_lines.values() if count > 0)
    rate = _clamp_rate(hit / found) if found > 0 else 0.0
    return FileCoverageMetrics(found, hit, rate)


def _build_cobertura_results(
    line_hits_by_file: dict[str, dict[int, int]],
    summary_rate_by_file: dict[str, float],
) -> dict[str, FileCoverageMetrics]:
    results: dict[str, FileCoverageMetrics] = {}
    for rel_path in sorted(set(line_hits_by_file) | set(summary_rate_by_file)):
        if rel_path in line_hits_by_file:
            results[rel_path] = _coverage_metrics_from_line_hits(line_hits_by_file[rel_path])
        else:
            results[rel_path] = FileCoverageMetrics(0, 0, summary_rate_by_file[rel_path])
    return results


def parse_cobertura_xml(text: str, project_root: Path) -> dict[str, FileCoverageMetrics]:
    """Parse Cobertura ``coverage.xml`` text safely into project-relative metrics."""
    if len(text.encode("utf-8")) > MAX_COVERAGE_REPORT_BYTES:
        raise CoverageReportError(
            f"Coverage XML exceeds maximum allowed size of {MAX_COVERAGE_REPORT_BYTES} bytes"
        )
    _validate_xml_declarations(text)
    root_elem = _parse_cobertura_root(text)
    _validate_cobertura_root(root_elem)
    sources = _cobertura_sources(root_elem)
    root = Path(project_root).resolve()
    line_hits_by_file, summary_rate_by_file = _collect_cobertura_coverage(
        root_elem, root, sources
    )
    return _build_cobertura_results(line_hits_by_file, summary_rate_by_file)


def _resolve_report_path(raw: Path, root: Path) -> Path:
    return raw if (raw.is_absolute() or raw.exists()) else (root / raw)


def _read_report_bytes(resolved: Path, report_path: Path | str) -> bytes:
    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(resolved, open_flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise CoverageReportError(f"Coverage report is not a regular file: {report_path}")
            fh = os.fdopen(fd, "rb")
        except BaseException:
            os.close(fd)
            raise
        with fh:
            return fh.read(MAX_COVERAGE_REPORT_BYTES + 1)
    except FileNotFoundError as exc:
        raise CoverageReportError(f"Coverage report file not found: {report_path}") from exc
    except IsADirectoryError as exc:
        raise CoverageReportError(f"Coverage report file not found: {report_path}") from exc
    except OSError as exc:
        raise CoverageReportError(f"Cannot read coverage report {report_path}: {exc}") from exc


def _decode_report_text(raw_bytes: bytes, report_path: Path | str) -> str:
    if len(raw_bytes) > MAX_COVERAGE_REPORT_BYTES:
        raise CoverageReportError(
            f"Coverage report exceeds maximum allowed size of {MAX_COVERAGE_REPORT_BYTES} bytes: {report_path}"
        )
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CoverageReportError(f"Cannot read coverage report {report_path}: {exc}") from exc


def load_coverage_report(
    report_path: Path | str,
    project_root: Path,
) -> dict[str, FileCoverageMetrics]:
    """Load and parse an LCOV or Cobertura XML coverage report from disk."""
    raw = Path(report_path)
    root = Path(project_root).resolve()
    resolved = _resolve_report_path(raw, root)
    raw_bytes = _read_report_bytes(resolved, report_path)
    text = _decode_report_text(raw_bytes, report_path)
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped:
        raise CoverageReportError(f"Coverage report is empty: {report_path}")
    if stripped.startswith("<") or resolved.suffix.lower() == ".xml":
        return parse_cobertura_xml(stripped, root)
    return parse_lcov(text, root)


__all__ = [
    "CoverageReportError",
    "FileCoverageMetrics",
    "MAX_COVERAGE_REPORT_BYTES",
    "load_coverage_report",
    "parse_cobertura_xml",
    "parse_lcov",
]
