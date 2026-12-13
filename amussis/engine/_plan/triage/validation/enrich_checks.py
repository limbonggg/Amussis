"""Enrichment and cluster-level validation helpers for triage stages."""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.base.coercions import coerce_mapping

# Path extraction is one left-to-right scan, not a backtracking pattern:
# _TOKEN_RE matches maximal runs of path characters in a single pass, then
# each token is validated segment by segment exactly once. No position is
# retried with a shorter prefix, so each character is visited a bounded
# number of times and a detail string of length n costs O(n) — including
# hostile slash-heavy text with no extension to match. Schemeless URLs get
# one bounded pre-pass over extended tokens (which also span ":") so an
# authority's port or userinfo is judged whole instead of leaking a tail
# token such as "8080/src/file.py".
_TOKEN_RE = re.compile(r"[\w@+.\-/\\]+")
_EXTENDED_TOKEN_RE = re.compile(r"[\w@+.\-/:\\]+")
# Only well-known TLDs make a dotted first segment a host name. An unknown
# TLD (``foo.bar``, ``My-App.xcodeproj``) is a dotted directory name, and
# extracting it beats suppressing a real path behind a host guess; scheme
# URLs are blanked regardless of TLD, so exotic-TLD hosts still lose their
# tails whenever they carry one.
_COMMON_TLDS = frozenset({
    "com", "org", "net", "edu", "gov", "mil", "int", "info", "biz", "name",
    "pro", "io", "co", "me", "ai", "dev", "xyz", "tech", "online",
    "site", "cloud", "digital", "network", "systems", "software", "security",
    "email", "group", "business", "services", "solutions", "blog", "news",
    "media", "video", "games", "art", "design", "studio", "agency", "museum",
    "travel",
    # Widely used country-code TLDs.
    "us", "uk", "de", "jp", "fr", "au", "ca", "cn", "br", "in", "it", "es",
    "nl", "se", "no", "fi", "dk", "nz", "za", "kr", "sg", "hk", "tw", "mx",
    "ar", "cl", "pl", "be", "at", "ch", "ie", "pt", "gr", "tr", "ru", "ua",
    "id", "vn", "th", "ph", "my",
})
_URL_RE = re.compile(r"https?://[^\s\"'<>`)\]]+")
_LINE_SUFFIX_RE = re.compile(r":\d+(?:[-:]\d+)?$")
_EXT_SWAPS = {".ts": ".tsx", ".tsx": ".ts", ".js": ".jsx", ".jsx": ".js"}
_VALID_EFFORTS = {"trivial", "small", "medium", "large"}


def strip_line_suffix(path_str: str) -> str:
    """Remove trailing :N, :N-M, :N:M line-number suffixes from a path."""
    return _LINE_SUFFIX_RE.sub("", path_str)


def _manual_clusters_with_issues(plan: PlanModel):
    """Yield manual clusters that still carry issue IDs."""
    for name, cluster in coerce_mapping(plan.get("clusters")).items():
        if cluster.get("auto") or not cluster_issue_ids(cluster):
            continue
        yield name, cluster


def _cluster_steps(cluster: dict) -> list[dict]:
    """Return structured action steps for one cluster."""
    return [
        step
        for step in (cluster.get("action_steps") or [])
        if isinstance(step, dict)
    ]


def _is_ascii_letter(char: str) -> bool:
    return "a" <= char <= "z" or "A" <= char <= "Z"


def _is_extension_char(char: str) -> bool:
    return (
        char in "+_"
        or _is_ascii_letter(char)
        or "0" <= char <= "9"
    )


def _segment_extension_end(text: str, seg_start: int, seg_end: int) -> int | None:
    """Return just past the extension in one segment, or None if it has none.

    The extension follows the last dot that is preceded by a non-empty stem
    and followed by a letter; it runs over letters, digits and underscores.
    Plus signs belong to the extension only as a trailing run at the very
    end of the segment (so ``main.c++`` keeps its suffix): an interior plus
    run ends the extension before it, and the caller treats that run as the
    separator before a following candidate. Scanning backwards for that dot
    visits each segment character once, and the plus-run lookahead visits
    each plus once more.
    """
    for dot in range(seg_end - 1, seg_start, -1):
        if text[dot] == "." and dot + 1 < seg_end and _is_ascii_letter(text[dot + 1]):
            end = dot + 1
            while end < seg_end and _is_extension_char(text[end]):
                if text[end] == "+":
                    run_end = end
                    while run_end < seg_end and text[run_end] == "+":
                        run_end += 1
                    if run_end == seg_end:
                        return seg_end
                    break
                end += 1
            return end
    return None


def _token_match_ends(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Return ``(candidate_start, match_end)`` pairs for one maximal token.

    A filename segment only counts when a directory part precedes it within
    its candidate: at least one character plus a separator (so a lone
    leading ``/`` does not qualify ``/file.py``, while
    ``/outside/src/file.py`` does). Earlier segments keep their match when
    a later segment has no usable extension, mirroring the prefix a greedy
    pattern would return. An interior plus run ends the current candidate
    at the extension before it (``src/file.ts+src/other.ts`` yields both
    paths), and the text after the run starts a fresh candidate scanned
    the same way.
    """
    matches: list[tuple[int, int]] = []
    cand_start = start
    match_end: int | None = None
    seg_start = start
    pos = start
    while pos <= end:
        if pos == end or text[pos] in "/\\":
            seg_end = pos
            if seg_start - cand_start >= 2:
                ext_end = _segment_extension_end(text, seg_start, seg_end)
                if ext_end is not None:
                    match_end = ext_end
                    if ext_end < seg_end and text[ext_end] == "+":
                        matches.append((cand_start, match_end))
                        nxt = ext_end
                        while nxt < seg_end and text[nxt] == "+":
                            nxt += 1
                        cand_start = nxt
                        seg_start = nxt
                        match_end = None
            if pos == end:
                break
            seg_start = pos + 1
        pos += 1
    if match_end is not None:
        matches.append((cand_start, match_end))
    return matches


def _is_ipv4_host(labels: list[str]) -> bool:
    """Return whether host labels form a dotted IPv4 quad."""
    return len(labels) == 4 and all(
        label.isdigit() and len(label) <= 3 and int(label) <= 255 for label in labels
    )


def _head_is_url_authority(head: str) -> bool:
    """Return whether an authority head (the text before the first ``/``) is a URL host.

    Userinfo before the last ``@`` and a numeric port after the host are
    stripped; the remaining host qualifies when it is an IPv4 quad, ends
    in a well-known TLD, or carries userinfo/port authority at all. An
    empty userinfo (``@scope``) is a scoped package, not an authority.
    """
    has_authority = False
    hostport = head
    if "@" in head:
        userinfo, hostport = head.rsplit("@", 1)
        if not userinfo:
            return False
        has_authority = True
    if ":" in hostport:
        host, _, port = hostport.partition(":")
        if not port.isdigit():
            return False
        has_authority = True
    else:
        host = hostport
    labels = host.split(".")
    for label in labels:
        if not label or any(
            not (char.isascii() and (char.isalnum() or char == "-")) for char in label
        ):
            return False
    if _is_ipv4_host(labels):
        return True
    if len(labels) >= 2 and labels[-1].lower() in _COMMON_TLDS:
        return True
    return has_authority


def _is_schemeless_url(token: str) -> bool:
    """Return whether a token starts with a schemeless URL authority.

    ``docs.python.org/3/...``, ``example.com:8080/src/file.py``,
    ``user@example.com/src/file.py`` and ``127.0.0.1:8000/src/file.py``
    are URLs, not in-repository paths. Only the head before the first
    ``/`` is judged; a backslash before any slash makes the token a
    Windows path, never a URL. A colon-glued prefix
    (``see:example.com:8080/...``) hides the real authority behind the
    first colon, so the suffix after that colon is retried as a head in
    its own right — it must qualify on its own (IPv4, well-known TLD, or
    its own userinfo/port), which keeps ``C:/...`` suffixes empty and
    ``src/file.ts:42`` heads (``src``) untouched.
    """
    slash = token.find("/")
    if slash <= 0:
        return False
    backslash = token.find("\\")
    if 0 <= backslash < slash:
        return False
    head = token[:slash]
    if _head_is_url_authority(head):
        return True
    if ":" not in head:
        return False
    return _head_is_url_authority(head.partition(":")[2])


def _blank_schemeless_urls(text: str) -> str:
    """Blank schemeless URL spans so their tails never tokenize as paths.

    Extended tokens also span ``:`` so ``example.com:8080/...`` is judged
    whole; without this pass the port would split off as a bogus
    ``8080/...`` path. One maximal-run pass plus per-head validation
    keeps the scan linear.
    """
    if "/" not in text:
        return text
    spans = [
        (match.start(), match.end())
        for match in _EXTENDED_TOKEN_RE.finditer(text)
        if _is_schemeless_url(match.group())
    ]
    if not spans:
        return text
    chars = list(text)
    for span_start, span_end in spans:
        chars[span_start:span_end] = [" "] * (span_end - span_start)
    return "".join(chars)


def _line_suffix_end(text: str, start: int) -> int:
    """Return just past an optional ``:N``, ``:N-M`` or ``:N:M`` suffix at ``start``."""
    if start >= len(text) or text[start] != ":":
        return start
    end = start + 1
    while end < len(text) and "0" <= text[end] <= "9":
        end += 1
    if end == start + 1:
        return start
    if end < len(text) and text[end] in "-:":
        extra_end = end + 1
        while extra_end < len(text) and "0" <= text[extra_end] <= "9":
            extra_end += 1
        if extra_end > end + 1:
            return extra_end
    return end


def _detail_paths(detail: str) -> list[str]:
    """Extract file paths from one step detail string.

    Scheme URLs and schemeless URLs are blanked first (the per-token
    schemeless check remains for colon-glued prefixes such as
    ``see:example.com/...``). Backslash separators are normalized to
    ``/`` so existence checks and directory grouping see one spelling on
    every platform.
    """
    if not detail:
        return []
    cleaned = _URL_RE.sub(" ", detail)
    cleaned = _blank_schemeless_urls(cleaned)
    paths: list[str] = []
    claimed_until = 0
    for token_match in _TOKEN_RE.finditer(cleaned):
        start, end = token_match.span()
        if _is_schemeless_url(token_match.group()):
            continue
        for cand_start, match_end in _token_match_ends(cleaned, start, end):
            suffix_end = _line_suffix_end(cleaned, match_end)
            emit_start = cand_start
            if emit_start < claimed_until:
                # Digits already consumed as the previous candidate's
                # line suffix must not be re-emitted as this candidate's
                # stem (``src/file.ts:42+src/other.ts``): resume after
                # the claimed span and any glued ``+`` separator run.
                emit_start = claimed_until
                while emit_start < match_end and cleaned[emit_start] == "+":
                    emit_start += 1
                if emit_start >= match_end:
                    claimed_until = max(claimed_until, suffix_end)
                    continue
            paths.append(cleaned[emit_start:suffix_end].replace("\\", "/"))
            claimed_until = max(claimed_until, suffix_end)
    return paths


def _path_exists_or_alt_exists(repo_root: Path, path_str: str) -> bool:
    """Return whether an in-repository path or ts/js sibling exists."""
    try:
        root = repo_root.resolve()
    except (OSError, RuntimeError, ValueError):
        return False

    candidate = root / strip_line_suffix(path_str).replace("\\", "/")
    alt_ext = _EXT_SWAPS.get(candidate.suffix)
    candidates = [candidate]
    if alt_ext:
        candidates.append(candidate.with_suffix(alt_ext))

    for item in candidates:
        try:
            resolved = item.resolve()
            if resolved.is_relative_to(root) and resolved.exists():
                return True
        except (OSError, RuntimeError, ValueError):
            continue
    return False


def underspecified_steps(plan: PlanModel) -> list[tuple[str, int, int]]:
    """Return (cluster_name, bare_count, total_count) for steps missing detail or issue_refs."""
    results: list[tuple[str, int, int]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = _cluster_steps(cluster)
        if not steps:
            continue
        bare = sum(
            1
            for step in steps
            if isinstance(step, dict) and (not step.get("detail") or not step.get("issue_refs"))
        )
        if bare > 0:
            results.append((name, bare, len(steps)))
    return results


def steps_with_bad_paths(plan: PlanModel, repo_root: Path) -> list[tuple[str, int, list[str]]]:
    """Return steps referencing file paths that don't exist on disk."""
    results: list[tuple[str, int, list[str]]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        for i, step in enumerate(_cluster_steps(cluster)):
            detail = step.get("detail", "")
            if not detail:
                continue
            bad = [
                path_str
                for path_str in _detail_paths(detail)
                if not _path_exists_or_alt_exists(repo_root, path_str)
            ]
            if bad:
                results.append((name, i + 1, bad))
    return results


def steps_without_effort(plan: PlanModel) -> list[tuple[str, int, int]]:
    """Return (cluster_name, missing_count, total) for steps without effort tags."""
    results: list[tuple[str, int, int]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = _cluster_steps(cluster)
        if not steps:
            continue
        missing = sum(
            1 for step in steps if isinstance(step, dict) and step.get("effort") not in _VALID_EFFORTS
        )
        if missing:
            results.append((name, missing, len(steps)))
    return results


def cluster_file_overlaps(plan: PlanModel) -> list[tuple[str, str, list[str]]]:
    """Return pairs of clusters with overlapping file references in step details."""
    cluster_files: dict[str, set[str]] = {}
    for name, cluster in _manual_clusters_with_issues(plan):
        paths: set[str] = set()
        for step in _cluster_steps(cluster):
            paths.update(_detail_paths(step.get("detail", "")))
        if paths:
            cluster_files[name] = paths

    overlaps: list[tuple[str, str, list[str]]] = []
    names = sorted(cluster_files.keys())
    for i, left in enumerate(names):
        for right in names[i + 1 :]:
            shared = cluster_files[left] & cluster_files[right]
            if shared:
                overlaps.append((left, right, sorted(shared)))
    return overlaps


def clusters_with_directory_scatter(
    plan: PlanModel,
    *,
    threshold: int = 5,
) -> list[tuple[str, int, list[str]]]:
    """Return clusters whose issues span too many unrelated directories."""
    results: list[tuple[str, int, list[str]]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        dirs: set[str] = set()
        for step in _cluster_steps(cluster):
            for path_str in _detail_paths(step.get("detail", "")):
                parts = path_str.split("/")
                if len(parts) >= 3:
                    dirs.add("/".join(parts[:3]))
                elif len(parts) >= 2:
                    dirs.add("/".join(parts[:2]))
        if len(dirs) >= threshold:
            results.append((name, len(dirs), sorted(dirs)[:6]))
    return results


def clusters_with_high_step_ratio(
    plan: PlanModel,
    *,
    max_ratio: float = 1.0,
) -> list[tuple[str, int, int, float]]:
    """Return clusters where step count exceeds issue count."""
    results: list[tuple[str, int, int, float]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = len(_cluster_steps(cluster))
        issues = len(cluster_issue_ids(cluster))
        if issues >= 3 and steps > 0:
            ratio = steps / issues
            if ratio > max_ratio:
                results.append((name, steps, issues, ratio))
    return results


def steps_missing_issue_refs(plan: PlanModel) -> list[tuple[str, int, int]]:
    """Return (cluster_name, missing_count, total) for steps without issue_refs."""
    results: list[tuple[str, int, int]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        steps = _cluster_steps(cluster)
        if not steps:
            continue
        missing = sum(1 for step in steps if not step.get("issue_refs"))
        if missing:
            results.append((name, missing, len(steps)))
    return results


def steps_with_vague_detail(plan: PlanModel, repo_root: Path) -> list[tuple[str, int, str]]:
    """Return steps with detail too vague to be executor-ready."""
    del repo_root
    results: list[tuple[str, int, str]] = []
    for name, cluster in _manual_clusters_with_issues(plan):
        for i, step in enumerate(_cluster_steps(cluster)):
            detail = step.get("detail", "")
            if not detail:
                results.append((name, i + 1, step.get("title", "(no title)")))
                continue
            has_path = bool(_detail_paths(detail))
            if len(detail) < 80 and not has_path:
                results.append((name, i + 1, step.get("title", "(no title)")))
    return results


def steps_referencing_skipped_issues(plan: dict) -> list[tuple[str, int, list[str]]]:
    """Return steps whose issue_refs include wontfixed/skipped issues."""
    wontfixed = set()
    for fid, issue in coerce_mapping(plan.get("issues")).items():
        if isinstance(issue, dict) and issue.get("status") in (Status.WONTFIX, "skipped"):
            wontfixed.add(fid)
    for fid in coerce_mapping(plan.get("wontfix")):
        wontfixed.add(fid)

    if not wontfixed:
        return []

    results: list[tuple[str, int, list[str]]] = []
    view = cast(PlanModel, plan)
    for name, cluster in _manual_clusters_with_issues(view):
        for i, step in enumerate(_cluster_steps(cluster)):
            refs = step.get("issue_refs") or []
            stale = [ref for ref in refs if ref in wontfixed]
            if stale:
                results.append((name, i + 1, stale))
    return results


__all__ = [
    "cluster_file_overlaps",
    "clusters_with_directory_scatter",
    "clusters_with_high_step_ratio",
    "steps_missing_issue_refs",
    "steps_referencing_skipped_issues",
    "steps_with_bad_paths",
    "steps_with_vague_detail",
    "steps_without_effort",
    "strip_line_suffix",
    "underspecified_steps",
]
