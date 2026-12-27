"""Path tokenization helpers for triage enrich checks."""

import re

# Path extraction is one left-to-right scan, not a backtracking pattern:
# maximal path-character runs in a single pass, each token validated
# segment by segment exactly once — O(n) even for hostile slash-heavy
# text. Schemeless URLs get one bounded pre-pass over extended tokens
# (which also span ":") so an authority's port or userinfo is judged whole.
_TOKEN_RE = re.compile(r"[\w@+.\-/\\]+")
_EXTENDED_TOKEN_RE = re.compile(r"[\w@+.\-/:\\]+")
# Only well-known TLDs make a dotted first segment a host name; an unknown
# TLD (``foo.bar``, ``My-App.xcodeproj``) is a dotted directory name.
# Scheme URLs are blanked regardless of TLD, so exotic-TLD hosts still
# lose their tails whenever they carry a scheme.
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


def _is_ascii_letter(char: str) -> bool:
    return "a" <= char <= "z" or "A" <= char <= "Z"


def _is_extension_char(char: str) -> bool:
    return char in "+_" or _is_ascii_letter(char) or "0" <= char <= "9"


def _plus_run_end(text: str, start: int, seg_end: int) -> int:
    """Return the index just past the ``+`` run starting at ``start``."""
    end = start
    while end < seg_end and text[end] == "+":
        end += 1
    return end


def _extension_char_end(text: str, dot: int, seg_end: int) -> int:
    """Return the end of the extension characters starting after ``dot``."""
    end = dot + 1
    while end < seg_end and text[end] != "+" and _is_extension_char(text[end]):
        end += 1
    return end


def _segment_extension_end(
    text: str, seg_start: int, seg_end: int
) -> tuple[int, bool] | None:
    """Return ``(extension_end, plus_split)`` for one segment piece, or None.

    Dots scan left to right once. A non-trailing plus run after an
    extension is a split; a trailing plus run belongs to it
    (``main.c++``). A later dot supersedes an earlier delimiter end.
    """
    fallback: int | None = None
    pos = seg_start
    while pos < seg_end:
        dot = text.find(".", pos, seg_end)
        if dot < 0:
            break
        if dot <= seg_start or dot + 1 >= seg_end or not _is_ascii_letter(text[dot + 1]):
            pos = dot + 1
            continue
        end = _extension_char_end(text, dot, seg_end)
        if end == seg_end:
            return end, False
        if text[end] == "+":
            if _plus_run_end(text, end, seg_end) == seg_end:
                return seg_end, False
            return end, True
        fallback = end
        pos = end
    return (fallback, False) if fallback is not None else None


def _scan_segment_piece(
    text: str,
    piece_start: int,
    seg_end: int,
    cand_start: int,
    resumed: bool,
    glued_bare: bool,
    match_end: int | None,
    matches: list[tuple[int, int]],
) -> tuple[int, bool, int | None]:
    """Scan one segment piece, recording plus-split matches and candidate state."""
    while piece_start < seg_end:
        found = _segment_extension_end(text, piece_start, seg_end)
        if found is None:
            break
        ext_end, plus_split = found
        if plus_split:
            matches.append((cand_start, ext_end))
            piece_start = _plus_run_end(text, ext_end, seg_end)
            cand_start = piece_start
            resumed = True
            match_end = None
            continue
        if (
            piece_start - cand_start >= 2
            or resumed
            or (glued_bare and ext_end == seg_end)
        ):
            match_end = ext_end
        break
    return cand_start, resumed, match_end


def _token_match_ends(
    text: str, start: int, end: int, *, resumed: bool = False
) -> list[tuple[int, int]]:
    """Return ``(candidate_start, match_end)`` pairs for one maximal token.

    A filename counts with a preceding directory part (``/file.py``
    alone does not qualify), ending a plus-resumed candidate, or
    ending at a non-trailing plus run, which terminates it wherever
    valid; scanning resumes after the run, bare filename allowed.
    """
    matches: list[tuple[int, int]] = []
    after_suffix = _line_suffix_end(text, end)
    glued_bare = (
        after_suffix > end and after_suffix < len(text) and text[after_suffix] == "+"
    )
    cand_start = start
    match_end: int | None = None
    seg_start = start
    pos = start
    while pos <= end:
        if pos == end or text[pos] in "/\\":
            seg_end = pos
            cand_start, resumed, match_end = _scan_segment_piece(
                text,
                seg_start,
                seg_end,
                cand_start,
                resumed,
                glued_bare and seg_end == end,
                match_end,
                matches,
            )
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


def _split_authority(head: str) -> tuple[str, bool]:
    """Return an authority's host and whether userinfo or a port earned evidence."""
    has_authority = False
    hostport = head
    if "@" in head:
        userinfo, hostport = head.rsplit("@", 1)
        has_authority = bool(userinfo)
    if ":" in hostport:
        host, _, port = hostport.partition(":")
        return host, has_authority or port.isdigit()
    return hostport, has_authority


def _is_valid_host_label(label: str) -> bool:
    return bool(label) and all(
        char.isascii() and (char.isalnum() or char == "-") for char in label
    )


def _head_is_url_authority(head: str) -> bool:
    """Return whether an authority head (the text before the first ``/``) is a URL host.

    Userinfo and a numeric port are evidence, not requirements: an empty
    userinfo or a non-numeric port adds no evidence but never disqualifies
    a host qualifying on IPv4, a well-known TLD (one trailing root dot
    stripped), or the other piece of evidence. ``@scope`` adds none.
    """
    host, has_authority = _split_authority(head)
    if host.endswith("."):
        host = host[:-1]
    labels = host.split(".")
    if not all(_is_valid_host_label(label) for label in labels):
        # Invalid label or not, earned authority evidence (userinfo,
        # numeric port) still classifies the span — otherwise the port
        # tail leaks back in as a bogus in-repo path.
        return has_authority
    if _is_ipv4_host(labels):
        return True
    if len(labels) >= 2 and labels[-1].lower() in _COMMON_TLDS:
        return True
    return has_authority


def _is_schemeless_url(token: str) -> bool:
    """Return whether a token starts with a schemeless URL authority.

    Only the head before the first ``/`` is judged; a backslash before
    any slash makes it a Windows path. A colon-glued prefix hides the
    real authority behind the first colon, so the suffix after it is
    retried as a head — it must qualify on its own, which keeps
    ``C:/...`` suffixes empty and ``src/file.ts:42`` heads untouched.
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

    Extended tokens span ``:`` so ``example.com:8080/...`` is judged
    whole instead of leaking a bogus ``8080/...`` tail path."""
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


def _digit_run_end(text: str, start: int) -> int:
    """Return the index just past the ASCII digit run starting at ``start``."""
    end = start
    while end < len(text) and "0" <= text[end] <= "9":
        end += 1
    return end


def _line_suffix_end(text: str, start: int) -> int:
    """Return just past an optional ``:N``, ``:N-M`` or ``:N:M`` suffix at ``start``."""
    if start >= len(text) or text[start] != ":":
        return start
    end = _digit_run_end(text, start + 1)
    if end == start + 1:
        return start
    if end < len(text) and text[end] in "-:":
        extra_end = _digit_run_end(text, end + 1)
        if extra_end > end + 1:
            return extra_end
    return end


def _resume_after_claimed(text: str, claimed_until: int, match_end: int) -> int | None:
    """Return where a candidate resumes past a claimed span and glued ``+`` run."""
    resume = claimed_until
    while resume < match_end and text[resume] == "+":
        resume += 1
    return resume if resume < match_end else None


def _emit_token_paths(
    cleaned: str,
    token_start: int,
    token_end: int,
    claimed_until: int,
    paths: list[str],
) -> int:
    """Append one token's matched paths and return the updated claimed boundary."""
    for cand_start, match_end in _token_match_ends(
        cleaned, token_start, token_end, resumed=token_start < claimed_until
    ):
        suffix_end = _line_suffix_end(cleaned, match_end)
        emit_start = cand_start
        if emit_start < claimed_until:
            # Digits already consumed as the previous candidate's
            # line suffix must not be re-emitted as this candidate's
            # stem (``src/file.ts:42+src/other.ts``): resume after
            # the claimed span and any glued ``+`` separator run.
            resume = _resume_after_claimed(cleaned, claimed_until, match_end)
            if resume is None:
                claimed_until = max(claimed_until, suffix_end)
                continue
            emit_start = resume
        paths.append(cleaned[emit_start:suffix_end].replace("\\", "/"))
        claimed_until = max(claimed_until, suffix_end)
    return claimed_until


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
        claimed_until = _emit_token_paths(cleaned, start, end, claimed_until, paths)
    return paths
