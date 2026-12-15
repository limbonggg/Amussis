"""Reflect-stage coverage-ledger parsing and issue-accounting helpers."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, cast

from amussis.engine._plan.triage.parsing import extract_issue_citations
from amussis.engine._plan.triage.parsing import build_short_id_maps

DecisionKind = Literal["cluster", "permanent_skip"]


@dataclass(frozen=True)
class ReflectDisposition:
    """One issue's intended disposition as declared by the reflect stage."""

    issue_id: str
    decision: DecisionKind
    target: str

    def to_dict(self) -> dict:
        """Serialize for JSON persistence in the embedded plan."""
        return {"issue_id": self.issue_id, "decision": self.decision, "target": self.target}

    @classmethod
    def from_dict(cls, data: dict | ReflectDisposition) -> ReflectDisposition:
        """Deserialize from persisted plan data, or pass through unchanged."""
        if isinstance(data, cls):
            return data
        payload = cast(dict, data)
        issue_id = payload.get("issue_id", "")
        target = payload.get("target", "")
        decision = decision_kind_or_none(payload.get("decision")) or "cluster"
        return cls(
            issue_id=issue_id if isinstance(issue_id, str) else "",
            decision=decision,
            target=target if isinstance(target, str) else "",
        )


@dataclass(frozen=True)
class _IdResolutionMaps:
    """Exact-case reflect token/slug maps composed from shared short-ID maps."""

    short_id_buckets: dict[str, list[str]]
    short_hex_map: dict[str, str]
    slug_prefix_map: dict[str, str]
    issue_tokens: dict[str, str]


def _build_id_resolution_maps(valid_ids: set[str]) -> _IdResolutionMaps:
    short_maps = build_short_id_maps(valid_ids)
    slug_prefix_map: dict[str, str] = {}
    issue_tokens: dict[str, str] = {}
    ambiguous_slugs: set[str] = set()
    for issue_id in sorted(valid_ids):
        parts = issue_id.rsplit("::", 1)
        short_id = parts[-1]
        bucket = short_maps.exact_buckets.get(short_id, [])
        issue_tokens[issue_id] = short_id if len(bucket) == 1 else issue_id
        slug = parts[0] if len(parts) == 2 else ""
        if not slug:
            continue
        if slug in ambiguous_slugs:
            continue
        if slug in slug_prefix_map:
            slug_prefix_map.pop(slug, None)
            ambiguous_slugs.add(slug)
            continue
        slug_prefix_map[slug] = issue_id
    return _IdResolutionMaps(
        short_id_buckets=short_maps.exact_buckets,
        short_hex_map=short_maps.exact_hex_map,
        slug_prefix_map=slug_prefix_map,
        issue_tokens=issue_tokens,
    )


def required_reflect_issue_tokens(valid_ids: set[str]) -> list[str]:
    """Return the exact ledger token required for each reflect issue."""
    maps = _build_id_resolution_maps(valid_ids)
    return [maps.issue_tokens[issue_id] for issue_id in sorted(valid_ids)]


def display_reflect_issue_tokens(
    issue_ids: list[str],
    *,
    valid_ids: set[str] | None = None,
) -> list[str]:
    """Return stable display tokens for issue IDs in user-facing messages."""
    maps = _build_id_resolution_maps(valid_ids or set(issue_ids))
    return [maps.issue_tokens.get(issue_id, issue_id) for issue_id in issue_ids]


def _clean_ledger_token(raw: str) -> str:
    token = raw.strip().strip("`").strip()
    if token.startswith("[") and token.endswith("]"):
        token = token[1:-1].strip()
    return token


_CANONICAL_LEDGER_PATTERNS = (
    re.compile(r"-\s*(.+?)\s*->\s*(\w+)\s+[\"']([^\"']+)[\"']"),
    re.compile(r"-\s*(.+?)\s*->\s*(\w+)\s+(\S+.*)"),
)
_COMPAT_LEDGER_PATTERNS = (
    re.compile(r"-\s*(.+?)\s*:\s*(\w+)\s+[\"']?([^\"']+?)[\"']?\s*$"),
    re.compile(r"-\s*([^,]+),\s*(\w+),\s*[\"']?([^\"',]+?)[\"']?\s*$"),
)
_TOKEN_ONLY_PATTERNS = (
    re.compile(r"-\s*(.+?)\s*->"),
    re.compile(r"-\s+(\S+)\s*$"),
)


def _parse_ledger_line_with_patterns(
    line: str,
    patterns: tuple[re.Pattern[str], ...],
) -> tuple[str, str | None, str | None]:
    for pattern in patterns:
        match = pattern.match(line)
        if match:
            token = _clean_ledger_token(match.group(1))
            return token, match.group(2).strip().lower(), match.group(3).strip().strip("\"'")
    return "", None, None


def _parse_token_only_ledger_line(line: str) -> tuple[str, str | None, str | None]:
    for pattern in _TOKEN_ONLY_PATTERNS:
        match = pattern.match(line)
        if not match:
            continue
        token = _clean_ledger_token(match.group(1))
        if token:
            return token, None, None
    return "", None, None


def _extract_ledger_entry(line: str) -> tuple[str, str | None, str | None]:
    """Parse one ledger line into ``(token, decision, target)``."""
    token, decision, target = _parse_ledger_line_with_patterns(line, _CANONICAL_LEDGER_PATTERNS)
    if token:
        return token, decision, target

    token, decision, target = _parse_ledger_line_with_patterns(line, _COMPAT_LEDGER_PATTERNS)
    if token:
        return token, decision, target

    return _parse_token_only_ledger_line(line)


def _resolve_token_to_id(
    token: str,
    valid_ids: set[str],
    maps: _IdResolutionMaps,
) -> str | None:
    if token in valid_ids:
        return token
    bucket = maps.short_id_buckets.get(token)
    if bucket and len(bucket) == 1:
        return bucket[0]
    for hex_token in re.findall(r"[0-9a-f]{8,}", token):
        resolved = maps.short_hex_map.get(hex_token)
        if resolved:
            return resolved
    return maps.slug_prefix_map.get(token.lower())


_CLUSTER_DECISIONS = frozenset({"cluster"})
_SKIP_DECISIONS = frozenset({"skip", "dismiss", "defer", "drop", "remove"})


def _normalize_decision(raw: str) -> str:
    lower = raw.lower()
    if lower in _CLUSTER_DECISIONS:
        return "cluster"
    if lower in _SKIP_DECISIONS:
        return "permanent_skip"
    return lower


def decision_kind_or_none(raw: object) -> DecisionKind | None:
    """Map a persisted decision string to a ``DecisionKind``, or ``None``.

    Accepts the canonical values plus the skip aliases reflect accepts
    (``skip``/``dismiss``/``defer``/``drop``/``remove``). Anything else --
    including non-strings and hand-edited garbage -- is ``None`` so callers
    flag it instead of casting the raw string into the ledger.
    """
    if not isinstance(raw, str):
        return None
    normalized = _normalize_decision(raw)
    if normalized == "cluster":
        return "cluster"
    if normalized == "permanent_skip":
        return "permanent_skip"
    return None


@dataclass
class _LedgerParseResult:
    """Combined output of a single pass over the Coverage Ledger section."""

    hits: Counter[str]
    dispositions: list[ReflectDisposition]
    found_section: bool


def _iter_coverage_ledger_lines(report: str) -> tuple[bool, list[str]]:
    found_section = False
    in_ledger = False
    lines: list[str] = []
    for raw_line in report.splitlines():
        line = raw_line.strip()
        if re.fullmatch(r"##\s+Coverage Ledger", line, re.IGNORECASE):
            found_section = True
            in_ledger = True
            continue
        if in_ledger and re.match(r"##\s+", line):
            break
        if in_ledger:
            lines.append(line)
    return found_section, lines


def _resolve_ledger_issue_id(
    *,
    token: str,
    line: str,
    valid_ids: set[str],
    maps: _IdResolutionMaps,
) -> str | None:
    issue_id = _resolve_token_to_id(token, valid_ids, maps)
    if issue_id:
        return issue_id
    for hex_token in re.findall(r"[0-9a-f]{8,}", line):
        resolved = maps.short_hex_map.get(hex_token)
        if resolved:
            return resolved
    return None


def _append_disposition_if_supported(
    dispositions: list[ReflectDisposition],
    *,
    issue_id: str,
    decision: str | None,
    target: str | None,
) -> None:
    parsed_decision = decision_kind_or_none(decision)
    if parsed_decision is None or not target:
        return
    dispositions.append(
        ReflectDisposition(
            issue_id=issue_id,
            decision=parsed_decision,
            target=target,
        )
    )


def _walk_coverage_ledger(
    report: str,
    valid_ids: set[str],
) -> _LedgerParseResult:
    maps = _build_id_resolution_maps(valid_ids)
    hits: Counter[str] = Counter()
    dispositions: list[ReflectDisposition] = []
    found_section, ledger_lines = _iter_coverage_ledger_lines(report)

    for line in ledger_lines:
        token, decision, target = _extract_ledger_entry(line)
        if not token:
            continue

        issue_id = _resolve_ledger_issue_id(
            token=token,
            line=line,
            valid_ids=valid_ids,
            maps=maps,
        )
        if not issue_id:
            continue
        hits[issue_id] += 1
        _append_disposition_if_supported(
            dispositions,
            issue_id=issue_id,
            decision=decision,
            target=target,
        )

    return _LedgerParseResult(
        hits=hits,
        dispositions=dispositions,
        found_section=found_section,
    )


def parse_reflect_dispositions(
    report: str,
    valid_ids: set[str],
) -> list[ReflectDisposition]:
    """Parse structured dispositions from the Coverage Ledger section."""
    return _walk_coverage_ledger(report, valid_ids).dispositions


def analyze_reflect_issue_accounting(
    *,
    report: str,
    valid_ids: set[str],
) -> tuple[set[str], list[str], list[str]]:
    """Return cited, missing, and duplicate issue IDs referenced by reflect."""
    result = _walk_coverage_ledger(report, valid_ids)
    if result.found_section and result.hits:
        cited = set(result.hits)
        duplicates = sorted(issue_id for issue_id, count in result.hits.items() if count > 1)
        missing = sorted(valid_ids - cited)
        return cited, missing, duplicates

    maps = _build_id_resolution_maps(valid_ids)
    cited = extract_issue_citations(report, valid_ids)
    for issue_id in valid_ids:
        if issue_id in report:
            cited.add(issue_id)

    short_hits = _collect_legacy_short_hex_hits(report, maps)
    cited.update(short_hits)

    duplicates = sorted(issue_id for issue_id, count in short_hits.items() if count > 1)
    missing = sorted(valid_ids - cited)
    return cited, missing, duplicates


def _collect_legacy_short_hex_hits(
    report: str,
    maps: _IdResolutionMaps,
) -> Counter[str]:
    short_hits: Counter[str] = Counter()
    for token in re.findall(r"[0-9a-f]{8,}", report):
        resolved = maps.short_hex_map.get(token)
        if resolved:
            short_hits[resolved] += 1
    return short_hits


def observe_auto_skipped_ids(dispositions: Mapping[str, object]) -> set[str]:
    """Issue IDs observe already dispositioned as permanent skips.

    The unified ``issue_dispositions`` map is the accounting truth shared by
    the reflect stage and the organize gate: an entry with
    ``decision_source == "observe_auto"`` and a skip decision is an explicit
    per-issue decision made by observe confirmation (false-positive /
    exaggerated verdicts), so reflect does not ledger it again. A bare
    ``observe_auto`` source without a skip decision does not exempt the
    issue — it still needs a reflect ledger entry.
    """
    skipped: set[str] = set()
    for issue_id, disposition in dispositions.items():
        if not isinstance(disposition, Mapping):
            continue
        if disposition.get("decision_source") != "observe_auto":
            continue
        if disposition.get("decision") in {"skip", "permanent_skip"}:
            skipped.add(issue_id)
    return skipped


def reflect_accounting_ids(
    valid_ids: set[str],
    dispositions: Mapping[str, object],
) -> set[str]:
    """Issue IDs the reflect ledger must account for exactly once.

    Every open review issue except those observe already auto-skipped;
    both the reflect recorder and the organize auto-confirm must derive
    their accounting set through this helper so the two gates cannot
    disagree about correct reflect work.
    """
    return set(valid_ids) - observe_auto_skipped_ids(dispositions)


def validate_reflect_accounting(
    *,
    report: str,
    valid_ids: set[str],
) -> tuple[bool, set[str], list[str], list[str]]:
    """Require the reflect report to account for each open issue exactly once."""
    cited, missing, duplicates = analyze_reflect_issue_accounting(
        report=report,
        valid_ids=valid_ids,
    )
    if not missing and not duplicates:
        return True, cited, missing, duplicates

    return False, cited, missing, duplicates


__all__ = [
    "ReflectDisposition",
    "analyze_reflect_issue_accounting",
    "decision_kind_or_none",
    "observe_auto_skipped_ids",
    "parse_reflect_dispositions",
    "reflect_accounting_ids",
    "validate_reflect_accounting",
]
