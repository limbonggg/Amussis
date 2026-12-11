"""Structured evidence parsing and validation for triage stage submissions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from amussis.base.output.terminal import safe_block, safe_display
from amussis.engine._plan.triage.parsing import build_short_id_maps


VERDICT_KEYWORDS = frozenset({
    "genuine",
    "false positive",
    "false-positive",
    "exaggerated",
    "over-engineering",
    "over engineering",
    "not-worth-it",
    "not worth it",
})

# A slashed path (`src/app.py`, `./src/app.py`), a bare root-level filename
# (`app.py`, `a.py`), or a bare filename with a one-character extension and a
# multi-character stem (`main.c`). The bare alternatives require a letter in
# the stem, so decimals (`0.95`) and prose abbreviations (`e.g.`, `i.e.` —
# one-character stem and extension both) never count as paths.
_EVIDENCE_PATH_RE = re.compile(
    r"(?:[\w.@-]+/[\w./@-]+\.\w+"
    r"|(?=[\w.@-]*[A-Za-z])[\w.@-]+\.\w{2,}"
    r"|(?=[\w-]*[A-Za-z])[\w-]{2,}\.[A-Za-z]\b)"
)


@dataclass
class EvidenceFailure:
    """A single evidence validation failure."""

    code: str
    message: str
    blocking: bool = True
    display_message: str | None = None


@dataclass
class ObserveAssessment:
    """A parsed per-issue assessment from an observe report (template format)."""

    issue_hash: str
    verdict: str
    verdict_reasoning: str = ""
    files_read: list[str] = field(default_factory=list)
    recommendation: str = ""


@dataclass
class ObserveEvidence:
    """Parsed observe-report evidence."""

    entries: list[ObserveAssessment] = field(default_factory=list)
    unparsed_citation_count: int = 0
    has_parseable_ids: bool = True


@dataclass
class ClusterVerdict:
    """A cluster-level verdict from observe-stage sampling."""

    cluster_name: str
    verdict: str
    sample_count: int = 0
    false_positive_rate: float = 0.0
    recommendation: str = ""


@dataclass
class DecisionLedger:
    """Parsed keep/tighten/skip coverage from a value-check report."""

    entries: dict[str, str] = field(default_factory=dict)
    duplicates: list[str] = field(default_factory=list)


def _normalise_verdict(raw: str) -> str | None:
    """Return a normalised verdict keyword, or None if not recognised."""
    lower = raw.lower().strip()
    for kw in VERDICT_KEYWORDS:
        if kw in lower:
            canonical = kw.replace("-", " ")
            return canonical
    return None


def _full_id_ci_index(valid_ids: set[str]) -> dict[str, str]:
    """Map each lowercased full issue ID to its canonical spelling.

    ``_flush_yaml_entry`` lowercases the report's ``- hash:`` token so a
    model's casing cannot break matching, then consulted ``valid_ids``
    case-sensitively. Every issue ID carrying an uppercase path segment --
    the ordinary shape of Python, TypeScript, C++, Kotlin and Java sources,
    and therefore most of any real corpus -- could never validate, so its
    entry was dropped and the issue read as "no verdict given".

    Collision-aware the same way :func:`~amussis.engine._plan.triage.parsing.build_short_id_maps`
    is: a key that would resolve to two distinct IDs is removed for good
    rather than silently overwritten, and the input is sorted so the result
    does not depend on set iteration order.
    """
    index: dict[str, str] = {}
    ambiguous: set[str] = set()
    for valid_id in sorted(valid_ids):
        key = valid_id.lower()
        if key in ambiguous:
            continue
        existing = index.get(key)
        if existing is None:
            index[key] = valid_id
        elif existing != valid_id:
            index.pop(key, None)
            ambiguous.add(key)
    return index


def _canonical_issue_token(
    token: str,
    short_map: dict[str, str],
    valid_ids: set[str],
    full_id_map: dict[str, str],
) -> str | None:
    """Resolve a report's ``- hash:`` token to the issue ID it names, or None.

    Order is load-bearing:

    1. **Exact spelling first.** A citation that matches a live issue
       character for character is attributed to that issue, never to a
       case-variant twin. Two IDs differing only in case (possible on
       case-sensitive filesystems) share one folded key, and that key is
       absent from ``full_id_map`` by design -- without this step the
       lowercased token would still direct-match the lowercase twin and
       silently misattribute the verdict.
    2. **Short form** (lowercased) resolves through ``short_map`` and is left
       as written: ``resolve_short_hash_to_full_id`` maps it later, and the
       unparsed-citation tally is keyed on short form.
    3. **Case-folded full ID** restores the canonical spelling via
       :func:`_full_id_ci_index` -- this is the E1 fix that lets CamelCase
       paths validate. A token whose folded key is ambiguous resolves to
       nothing and is dropped rather than guessed.
    """
    if token in valid_ids:
        return token
    lowered = token.lower()
    if lowered in short_map:
        return lowered
    return full_id_map.get(lowered)


_YAML_HASH_RE = re.compile(r"^\s*-?\s*hash\s*:\s*(\S+)", re.IGNORECASE)
_YAML_VERDICT_RE = re.compile(r"^\s*verdict\s*:\s*(.+)", re.IGNORECASE)
_YAML_REASONING_RE = re.compile(r"^\s*verdict_reasoning\s*:\s*(.+)", re.IGNORECASE)
_YAML_FILES_RE = re.compile(r"^\s*files_read\s*:\s*(.+)", re.IGNORECASE)
_YAML_RECOMMENDATION_RE = re.compile(r"^\s*recommendation\s*:\s*(.+)", re.IGNORECASE)
_YAML_CLUSTER_RE = re.compile(r"^\s*-?\s*cluster\s*:\s*(\S+)", re.IGNORECASE)

def _parse_yaml_files_field(raw: str) -> list[str]:
    """Parse the files_read field — supports [a, b] list or single path."""
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    paths = [p.strip().strip("'\"") for p in raw.split(",")]
    return [p for p in paths if p]


def _flush_yaml_entry(
    current: dict,
    short_map: dict[str, str],
    valid_ids: set[str],
    full_id_map: dict[str, str],
) -> ObserveAssessment | None:
    """Convert a collected YAML-like entry dict into an ObserveAssessment, or None if invalid."""
    token = current.get("hash", "")
    if not token:
        return None
    issue_hash = _canonical_issue_token(token, short_map, valid_ids, full_id_map)
    if issue_hash is None:
        return None
    raw_verdict = current.get("verdict", "")
    verdict = _normalise_verdict(raw_verdict)
    if not verdict:
        return None
    return ObserveAssessment(
        issue_hash=issue_hash,
        verdict=verdict,
        verdict_reasoning=current.get("verdict_reasoning", ""),
        files_read=current.get("files_read", []),
        recommendation=current.get("recommendation", ""),
    )


def _parse_yaml_template(
    report: str,
    short_map: dict[str, str],
    valid_ids: set[str],
    full_id_map: dict[str, str],
) -> list[ObserveAssessment]:
    """Parse YAML-like template entries from report text."""
    entries: list[ObserveAssessment] = []
    current: dict | None = None

    for line in report.splitlines():
        m_hash = _YAML_HASH_RE.match(line)
        if m_hash:
            if current is not None:
                entry = _flush_yaml_entry(current, short_map, valid_ids, full_id_map)
                if entry:
                    entries.append(entry)
            current = {"hash": m_hash.group(1).strip()}
            continue

        if _YAML_CLUSTER_RE.match(line):
            # A `- cluster:` block (the prompt-order trailer after the issue
            # entries, or a block between entries) ends the pending entry.
            # Without this boundary the trailer's verdict/recommendation lines
            # overwrote the last entry's, and flush then dropped it silently
            # (`genuine` -> `actionable` is not a recognised issue verdict).
            if current is not None:
                entry = _flush_yaml_entry(current, short_map, valid_ids, full_id_map)
                if entry:
                    entries.append(entry)
                current = None
            continue

        if current is None:
            continue

        m_verdict = _YAML_VERDICT_RE.match(line)
        if m_verdict:
            current["verdict"] = m_verdict.group(1).strip()
            continue

        m_reasoning = _YAML_REASONING_RE.match(line)
        if m_reasoning:
            current["verdict_reasoning"] = m_reasoning.group(1).strip()
            continue

        m_files = _YAML_FILES_RE.match(line)
        if m_files:
            current["files_read"] = _parse_yaml_files_field(m_files.group(1))
            continue

        m_rec = _YAML_RECOMMENDATION_RE.match(line)
        if m_rec:
            current["recommendation"] = m_rec.group(1).strip()
            continue

    if current is not None:
        entry = _flush_yaml_entry(current, short_map, valid_ids, full_id_map)
        if entry:
            entries.append(entry)

    return entries


def parse_observe_evidence(report: str, valid_ids: set[str]) -> ObserveEvidence:
    """Parse assessment entries from an observe-stage report.

    Supports the YAML-like template format:
    hash/verdict/verdict_reasoning/files_read/recommendation
    """
    short_maps = build_short_id_maps(valid_ids)
    short_map = {
        short_id: issue_ids[0]
        for short_id, issue_ids in short_maps.normalized_buckets.items()
        if len(issue_ids) == 1
    }
    entries = _parse_yaml_template(report, short_map, valid_ids, _full_id_ci_index(valid_ids))

    valid_short_hashes = set(short_map.keys())
    all_hashes_in_report = {
        match.group(1).lower()
        for line in report.splitlines()
        if (match := _YAML_HASH_RE.match(line))
    }
    cited_hashes = all_hashes_in_report & valid_short_hashes
    parsed_hashes = {e.issue_hash for e in entries}
    unparsed = len(cited_hashes - parsed_hashes)

    return ObserveEvidence(
        entries=entries,
        unparsed_citation_count=unparsed,
        has_parseable_ids=bool(short_map),
    )


_OBSERVE_TEMPLATE_HINT = (
    "  Required template per issue:\n"
    "    - hash: <hash>\n"
    "      verdict: genuine | false-positive | exaggerated | over-engineering | not-worth-it\n"
    "      verdict_reasoning: <why this verdict>\n"
    "      files_read: [<file paths>]\n"
    "      recommendation: <what to do>"
)


def validate_observe_evidence(
    evidence: ObserveEvidence,
    issue_count: int,
) -> list[EvidenceFailure]:
    """Validate parsed observe evidence — field presence only, no quality thresholds."""
    if issue_count == 0:
        return []

    if not evidence.has_parseable_ids:
        return []

    failures: list[EvidenceFailure] = []

    if not evidence.entries:
        failures.append(EvidenceFailure(
            code="no_verdicts",
            message=(
                "No per-issue assessment entries found in report.\n"
                "\n"
                f"{_OBSERVE_TEMPLATE_HINT}\n"
                "\n"
                "  Example:\n"
                "    - hash: 34580232\n"
                "      verdict: false-positive\n"
                "      verdict_reasoning: Uses branded string union KnownTaskType\n"
                "      files_read: [src/types/database.ts]\n"
                "      recommendation: No action needed"
            ),
        ))
        return failures

    missing_reasoning: list[ObserveAssessment] = []
    missing_files: list[ObserveAssessment] = []
    missing_recommendation: list[ObserveAssessment] = []

    for entry in evidence.entries:
        if not entry.verdict_reasoning.strip():
            missing_reasoning.append(entry)
        if not entry.files_read:
            missing_files.append(entry)
        if not entry.recommendation.strip():
            missing_recommendation.append(entry)

    def _presence_failure(
        code: str, field_name: str, detail_label: str, entries: list[ObserveAssessment]
    ) -> EvidenceFailure:
        """Build one field-presence failure with a raw and a sanitized copy.

        ``message`` is the machine-readable canonical text and keeps the
        report's own bytes; ``display_message`` is what the terminal and the
        refusal channel print. The two differ only in the per-entry fragment:
        an ``issue_hash`` is copied out of the report and a ``verdict`` is
        report text, so both are model- and repository-controlled. Composed raw,
        a hash carrying control sequences rode the refusal to stderr. Each
        fragment goes through :func:`safe_display` before it joins the multiline
        display copy, so the block's own newlines survive and the untrusted
        bytes do not.
        """
        def render(examples: str) -> str:
            return (
                f"{len(entries)} of {len(evidence.entries)} assessment(s) "
                f"have no {field_name}.\n"
                "\n"
                f"{_OBSERVE_TEMPLATE_HINT}\n"
                "\n"
                f"  Entries missing {detail_label}:\n{examples}"
            )

        selected = entries[:5]
        return EvidenceFailure(
            code=code,
            message=render(
                "\n".join(f"    [{e.issue_hash}] {e.verdict}" for e in selected)
            ),
            display_message=render(
                "\n".join(
                    f"    [{safe_display(e.issue_hash, limit=0)}] "
                    f"{safe_display(e.verdict, limit=0)}"
                    for e in selected
                )
            ),
        )

    if missing_reasoning:
        failures.append(
            _presence_failure(
                "missing_verdict_reasoning", "verdict_reasoning", "reasoning", missing_reasoning
            )
        )

    if missing_files:
        failures.append(
            _presence_failure("missing_files_read", "files_read", "files_read", missing_files)
        )

    if missing_recommendation:
        failures.append(
            _presence_failure(
                "missing_recommendation", "recommendation", "recommendation", missing_recommendation
            )
        )

    return failures


_SKIP_LINE_RE = re.compile(
    r"(?:skip|dismiss|defer|drop|remove)\s*:\s*\[?([0-9a-f]{6,})\]?\s*[(\-—–:]*\s*(.+)",
    re.IGNORECASE,
)


def validate_reflect_skip_evidence(report: str) -> list[EvidenceFailure]:
    """Validate that skip reasons in a reflect report are non-empty."""
    failures: list[EvidenceFailure] = []
    bad_skips: list[tuple[str, str]] = []

    for line in report.splitlines():
        m = _SKIP_LINE_RE.search(line)
        if not m:
            continue
        issue_hash = m.group(1)
        reason = m.group(2).strip().rstrip(")")

        if not reason.strip():
            bad_skips.append((issue_hash, reason))

    if bad_skips:
        failing_examples = "\n".join(
            f'    [{h}] "{r}"' for h, r in bad_skips[:5]
        )
        failures.append(EvidenceFailure(
            code="vague_skip_reason",
            message=(
                f"{len(bad_skips)} skip reason(s) are empty.\n"
                "\n"
                "  Required format:\n"
                "    Skip: [<hash>] (<reason for skipping>)\n"
                "\n"
                f"  Failing skips:\n{failing_examples}"
            ),
        ))

    return failures


def validate_report_references_clusters(
    report: str,
    cluster_names: list[str],
) -> list[EvidenceFailure]:
    """Check that at least one cluster name appears in the report."""
    if not cluster_names:
        return []

    report_lower = report.lower()
    for name in cluster_names:
        if name.lower() in report_lower:
            return []

    failures: list[EvidenceFailure] = []
    raw_names_str = ", ".join(cluster_names[:5])
    display_names_str = ", ".join(
        safe_display(name, limit=0) for name in cluster_names[:5]
    )
    suffix = f" ... ({len(cluster_names)} total)" if len(cluster_names) > 5 else ""
    failures.append(EvidenceFailure(
        code="no_cluster_mention",
        message=(
            f"Report references none of the {len(cluster_names)} cluster name(s).\n"
            "\n"
            "  The report must mention at least one cluster by name to prove\n"
            "  awareness of the plan structure.\n"
            "\n"
            f"  Cluster names: {raw_names_str}{suffix}"
        ),
        display_message=(
            f"Report references none of the {len(cluster_names)} cluster name(s).\n"
            "\n"
            "  The report must mention at least one cluster by name to prove\n"
            "  awareness of the plan structure.\n"
            "\n"
            f"  Cluster names: {display_names_str}{suffix}"
        ),
    ))
    return failures


def validate_report_has_file_paths(report: str) -> list[EvidenceFailure]:
    """Check that at least one file path appears in the report."""
    if _EVIDENCE_PATH_RE.search(report):
        return []
    return [EvidenceFailure(
        code="no_file_paths_in_report",
        message=(
            "Report references no file paths (need at least 1).\n"
            "\n"
            "  The sense-check report must prove code was read. Include specific\n"
            "  file paths and line numbers for verified steps.\n"
            "  A bare root-level filename (e.g. `app.py`) counts as a path.\n"
            "\n"
            "  Example:\n"
            "    Verified src/services/funds.ts lines 45-67: function signature\n"
            "    matches step description. Effort tag 'small' is accurate."
        ),
    )]


_CLUSTER_VERDICT_KEYWORDS = frozenset({
    "actionable", "mostly-false-positives", "mostly false positives",
    "mixed", "low-value", "low value",
})

_YAML_SAMPLE_COUNT_RE = re.compile(r"^\s*sample_count\s*:\s*(\d+)", re.IGNORECASE)
_YAML_FP_RATE_RE = re.compile(r"^\s*false_positive_rate\s*:\s*([\d.]+)", re.IGNORECASE)


def parse_cluster_verdicts(report: str) -> list[ClusterVerdict]:
    """Parse cluster-level verdicts from an observe-stage report.

    Supports YAML-like format:
        - cluster: auto/security-B602
          verdict: mostly-false-positives
          sample_count: 5
          false_positive_rate: 0.8
          recommendation: skip
    """
    verdicts: list[ClusterVerdict] = []
    current: dict | None = None

    for line in report.splitlines():
        m_cluster = _YAML_CLUSTER_RE.match(line)
        if m_cluster:
            if current is not None:
                v = _flush_cluster_verdict(current)
                if v:
                    verdicts.append(v)
            current = {"cluster": m_cluster.group(1).strip()}
            continue

        if _YAML_HASH_RE.match(line):
            # Mirror boundary: an issue entry after a cluster block ends the
            # pending cluster verdict instead of overwriting its fields.
            if current is not None:
                v = _flush_cluster_verdict(current)
                if v:
                    verdicts.append(v)
                current = None
            continue

        if current is None:
            continue

        m_verdict = _YAML_VERDICT_RE.match(line)
        if m_verdict:
            current["verdict"] = m_verdict.group(1).strip()
            continue

        m_sample = _YAML_SAMPLE_COUNT_RE.match(line)
        if m_sample:
            current["sample_count"] = int(m_sample.group(1))
            continue

        m_fp = _YAML_FP_RATE_RE.match(line)
        if m_fp:
            try:
                current["false_positive_rate"] = float(m_fp.group(1))
            except ValueError:
                pass
            continue

        m_rec = _YAML_RECOMMENDATION_RE.match(line)
        if m_rec:
            current["recommendation"] = m_rec.group(1).strip()
            continue

    if current is not None:
        v = _flush_cluster_verdict(current)
        if v:
            verdicts.append(v)

    return verdicts


def _flush_cluster_verdict(current: dict) -> ClusterVerdict | None:
    """Convert a collected cluster verdict dict into a ClusterVerdict."""
    cluster_name = current.get("cluster", "")
    if not cluster_name:
        return None
    raw_verdict = current.get("verdict", "")
    if not raw_verdict:
        return None
    return ClusterVerdict(
        cluster_name=cluster_name,
        verdict=raw_verdict.lower().strip(),
        sample_count=current.get("sample_count", 0),
        false_positive_rate=current.get("false_positive_rate", 0.0),
        recommendation=current.get("recommendation", ""),
    )


_VALUE_LEDGER_RE = re.compile(
    r"^\s*-\s*(?P<target>.+?)\s*->\s*(?P<decision>keep|tighten|skip)\s*$",
    re.IGNORECASE,
)


def parse_value_check_decision_ledger(report: str) -> DecisionLedger:
    """Parse `## Decision Ledger` lines from a value-check report."""
    entries: dict[str, str] = {}
    duplicates: list[str] = []
    for line in report.splitlines():
        match = _VALUE_LEDGER_RE.match(line)
        if match is None:
            continue
        target = match.group("target").strip()
        decision = match.group("decision").strip().lower()
        if target in entries:
            duplicates.append(target)
            continue
        entries[target] = decision
    return DecisionLedger(entries=entries, duplicates=duplicates)


def format_evidence_failures(
    failures: list[EvidenceFailure],
    *,
    stage_label: str,
) -> str:
    """Format evidence failures into the raw machine-readable rejection message."""
    blocking = [f for f in failures if f.blocking]
    advisory = [f for f in failures if not f.blocking]
    parts: list[str] = []

    for f in blocking:
        parts.append(f"  REJECTED: {f.message}")

    for f in advisory:
        parts.append(f"  Warning: {f.message}")

    return "\n\n".join(parts)

def format_evidence_failures_for_display(
    failures: list[EvidenceFailure],
    *,
    stage_label: str,
) -> str:
    """Format evidence failures into the plain-text block every stage refuses with.

    This is the refusal channel's choke point: observe, reflect, organize and
    sense-check all raise from this return value, so the control-byte rewrite
    lives HERE rather than at each call site. A call site that wrapped its own
    :func:`safe_block` copy would be a second sanitizer, and the two would
    drift -- the uncovered sites would keep leaking while the covered ones
    looked safe.

    Both branches are rewritten, not just the missing-``display_message``
    fallback: a producer that composes ``display_message`` from unsanitized
    fragments is a bug in that producer, and the terminal must not inherit it.
    The rewrite is idempotent on a correctly composed block -- ``safe_block``
    keeps ``\\n`` and ``\\t`` and only touches non-printables -- so canonical
    output is byte-identical either way, and the raw machine-readable twin
    :func:`format_evidence_failures` still ships the report's own bytes.
    """
    blocking = [f for f in failures if f.blocking]
    advisory = [f for f in failures if not f.blocking]
    parts: list[str] = []

    for f in blocking:
        parts.append(
            f"  REJECTED: {f.display_message}"
            if f.display_message is not None
            else f"  REJECTED: {f.message}"
        )

    for f in advisory:
        parts.append(
            f"  Warning: {f.display_message}"
            if f.display_message is not None
            else f"  Warning: {f.message}"
        )

    return safe_block("\n\n".join(parts))


def resolve_short_hash_to_full_id(short_hash: str, valid_ids: set[str]) -> str | None:
    """Resolve a short hash to a full issue ID using collision-aware resolution.

    Uses ``build_short_id_maps`` from ``triage.parsing`` to handle
    ambiguous short hashes safely (drops collisions rather than silently
    overwriting).
    """

    maps = build_short_id_maps(valid_ids)
    if short_hash in valid_ids:
        return short_hash
    short_hash = short_hash.lower()
    bucket = maps.normalized_buckets.get(short_hash)
    if bucket and len(bucket) == 1:
        return bucket[0]
    resolved = maps.short_hex_map.get(short_hash)
    if resolved:
        return resolved
    return None


__all__ = [
    "ClusterVerdict",
    "DecisionLedger",
    "EvidenceFailure",
    "ObserveAssessment",
    "ObserveEvidence",
    "VERDICT_KEYWORDS",
    "format_evidence_failures",
    "parse_cluster_verdicts",
    "parse_value_check_decision_ledger",
    "parse_observe_evidence",
    "resolve_short_hash_to_full_id",
    "validate_observe_evidence",
    "validate_reflect_skip_evidence",
    "validate_report_has_file_paths",
    "validate_report_references_clusters",
]
