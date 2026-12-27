"""Structural Rust text scanners for the review abstraction signals."""

import re

_STRUCT_DECL_RE = re.compile(
    r"(?m)^[ \t]*(?:pub(?:\([^)]*\))?[ \t]+)*struct[ \t]+([A-Za-z_]\w*)"
)
_FIELD_RE = re.compile(r"(?:pub(?:\([^)]*\))?[ \t]+)?([A-Za-z_]\w*)[ \t]*:")
_IDENT_RE = re.compile(r"[A-Za-z_]\w*")
_SELF_CHAIN_RE = re.compile(r"self(?:\.(?:[A-Za-z_]\w*|\d+))+")


def _matching_brace(text: str, open_pos: int) -> int | None:
    depth = 0
    for index in range(open_pos, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def _matching_angle_close(text: str, open_pos: int) -> int | None:
    """Index of the `>` matching the `<` at *open_pos*, nesting-aware.

    Regexes cannot balance nested generics (``Vec<u64>`` inside
    ``HashMap<String, Vec<u64>>``), so turbofish skipping scans angle
    depth instead. `->`/`=>` arrows are skipped as a unit so a
    fn-pointer return arrow inside generic args never closes a bracket.
    """
    depth = 0
    index = open_pos
    while index < len(text):
        if text.startswith(("->", "=>"), index):
            index += 2
            continue
        char = text[index]
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _matching_paren_close(text: str, open_pos: int) -> int | None:
    depth = 0
    for index in range(open_pos, len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


def _strip_return_prefix(statement: str) -> str:
    if statement.startswith("return "):
        return statement[len("return ") :].lstrip()
    return statement


def _skip_turbofishes(text: str, pos: int) -> int | None:
    while text.startswith("::<", pos):
        close = _matching_angle_close(text, pos + 2)
        if close is None:
            return None
        pos = close + 1
    return pos


def _free_path_target(text: str) -> tuple[str, int] | None:
    pos = 2 if text.startswith("::") else 0
    while True:
        ident = _IDENT_RE.match(text, pos)
        if ident is None:
            return None
        target = ident.group(0)
        pos = ident.end()
        if text.startswith("::<", pos):
            close = _matching_angle_close(text, pos + 2)
            if close is None:
                return None
            pos = close + 1
        if text.startswith("::", pos) and not text.startswith("::<", pos):
            pos += 2
            continue
        return target, pos


def _self_chain_target(text: str) -> tuple[str, int] | None:
    self_match = _SELF_CHAIN_RE.match(text)
    if self_match is None:
        return None
    pos = _skip_turbofishes(text, self_match.end())
    if pos is None:
        return None
    return self_match.group(0), pos


def _parse_call_tail(text: str, pos: int) -> bool:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text) or text[pos] != "(":
        return False
    close_pos = _matching_paren_close(text, pos)
    if close_pos is None:
        return False
    tail = text[close_pos + 1 :].strip()
    while tail.endswith(".await") or tail.endswith("?"):
        tail = tail[: -len(".await")] if tail.endswith(".await") else tail[:-1]
        tail = tail.rstrip()
    return not tail


def _passthrough_target(statement: str) -> str | None:
    """Call target when *statement* is exactly one call expression.

    The target path is scanned segment by segment, skipping each
    turbofish ``::<...>`` by angle depth, so nested generics such as
    ``inner::<HashMap<String, Vec<u64>>>(id)`` parse as one call. The
    returned target is the `self.…` chain (identifier or tuple-field
    segments, method turbofish dropped), or the final path segment for
    a free/path call.
    """
    text = _strip_return_prefix(statement)
    resolved = _self_chain_target(text)
    if resolved is None:
        resolved = _free_path_target(text)
    if resolved is None:
        return None
    target, pos = resolved
    if not _parse_call_tail(text, pos):
        return None
    return target


def _for_binder_is_hrtb(header: str, pos: int) -> bool:
    while pos < len(header) and header[pos].isspace():
        pos += 1
    if pos >= len(header) or header[pos] != "<":
        return False
    angle_pos = pos + 1
    while angle_pos < len(header) and header[angle_pos].isspace():
        angle_pos += 1
    return angle_pos < len(header) and header[angle_pos] == "'"


def _is_trait_impl_header(header: str) -> bool:
    """True when *header* carries a top-level ``Trait for Type`` separator.

    The header is the text after an impl's first path. Only a `for` at
    zero angle/bracket/paren depth, before any `where`, separates trait
    from type — except an `for<'a>` HRTB binder (`for` + `<` + lifetime),
    which never does. A `for` opening a qualified path
    (``for <T as Trait>::Item``) is a separator. Bounds after `where` —
    e.g. `T: for<'a> Bar<'a>` on an inherent impl — are never separators,
    so such impls stay inherent.
    """
    depth = 0
    index = 0
    while index < len(header):
        if header.startswith(("->", "=>"), index):
            index += 2
            continue
        char = header[index]
        if char in "<([":
            depth += 1
        elif char in ">)]":
            depth = max(0, depth - 1)
        elif depth == 0 and (char.isalpha() or char == "_"):
            ident = _IDENT_RE.match(header, index)
            if ident is not None:
                word = ident.group(0)
                if word == "where":
                    return False
                if word == "for" and not _for_binder_is_hrtb(header, ident.end()):
                    return True
                index = ident.end()
                continue
        index += 1
    return False


def _split_top_level(body: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in body:
        if char in "<([{":
            depth += 1
        elif char in ">)]}":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            segment = "".join(current).strip()
            if segment:
                parts.append(segment)
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _struct_body_boundary(text: str, match: re.Match[str]) -> int:
    return min(
        (pos for pos in (text.find(ch, match.end()) for ch in "{(;") if pos != -1),
        default=-1,
    )


def _struct_field_names(body: str) -> set[str]:
    names: set[str] = set()
    for segment in _split_top_level(body):
        candidate = segment.rsplit("]", 1)[-1].strip()
        field_match = _FIELD_RE.match(candidate)
        if field_match and field_match.group(1) != "where":
            names.add(field_match.group(1))
    return names


def _struct_fields(text: str) -> dict[str, set[str]]:
    """Map braced-struct type names to their field names."""
    fields_by_type: dict[str, set[str]] = {}
    for match in _STRUCT_DECL_RE.finditer(text):
        boundary = _struct_body_boundary(text, match)
        if boundary == -1 or text[boundary] != "{":
            continue
        close = _matching_brace(text, boundary)
        if close is None:
            continue
        names = _struct_field_names(text[boundary + 1 : close])
        if names:
            fields_by_type.setdefault(match.group(1), set()).update(names)
    return fields_by_type
