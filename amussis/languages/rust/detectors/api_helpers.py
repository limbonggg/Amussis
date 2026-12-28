"""Helper predicates for the Rust public-API detectors."""

from __future__ import annotations

import re

_PUBLIC_FIELD_DECL_RE = re.compile(r"(?m)^\s*pub\s+([A-Za-z_]\w*)\s*:\s*([^,\n]+)")

_REPR_C_RE = re.compile(r"#\s*\[\s*repr\s*\(([^)]*)\)")


def _attrs_have_repr_c(attrs: str) -> bool:
    """True when any #[repr(...)] attribute lists the C token.

    Handles `#[repr(C, packed)]` and spaced `#[repr( C )]` — substring
    `repr(c)` missed both, minting FFI false positives.
    """
    lowered = attrs.lower()
    for match in _REPR_C_RE.finditer(lowered):
        if any(t.strip() == "c" for t in match.group(1).split(",")):
            return True
    return False


def _has_non_exhaustive_attr(attrs: str) -> bool:
    if _attrs_have_repr_c(attrs):
        return True
    return any(
        token in attrs for token in ("non_exhaustive", "pyclass", "doc(hidden)")
    )


def _has_unstable_preamble(preamble: str) -> bool:
    return any(
        token in preamble
        for token in ("unstable", "internal", "not part of the stable api")
    )


def _looks_like_public_error_type(content: str, type_name: str) -> bool:
    if not type_name.endswith("Error"):
        return False
    display_impl = re.search(
        rf"impl(?:\s*<[^>]+>)?\s+(?:core::fmt::Display|std::fmt::Display)\s+for\s+{re.escape(type_name)}\b",
        content,
    )
    error_impl = re.search(
        rf"impl(?:\s*<[^>]+>)?\s+(?:std::error::Error|core::error::Error)\s+for\s+{re.escape(type_name)}\b",
        content,
    )
    return bool(display_impl or error_impl)


def _is_scalar_public_field_type(field_type: str) -> bool:
    normalized = re.sub(r"\s+", "", field_type)
    return normalized in {
        "bool",
        "char",
        "usize",
        "isize",
        "u8",
        "u16",
        "u32",
        "u64",
        "u128",
        "i8",
        "i16",
        "i32",
        "i64",
        "i128",
        "f32",
        "f64",
    }


def _looks_like_small_scalar_record(body: str) -> bool:
    fields = list(_PUBLIC_FIELD_DECL_RE.findall(body))
    if not 2 <= len(fields) <= 3:
        return False
    return all(_is_scalar_public_field_type(field_type) for _, field_type in fields)


def _has_doc_comments(metadata: str) -> bool:
    return "///" in metadata or "//!" in metadata
