"""Shared FunctionInfo builders for the dupes-pipeline tests."""

from __future__ import annotations

import hashlib

from amussis.engine.detectors.base import FunctionInfo


def make_function_info(name: str, file: str, lines: list[str]) -> FunctionInfo:
    """Build one normalized FunctionInfo whose body is *lines*."""
    normalized = "\n".join(line.strip() for line in lines)
    return FunctionInfo(
        name=name,
        file=file,
        line=1,
        end_line=len(lines) + 1,
        loc=len(lines),
        body="\n".join(lines),
        normalized=normalized,
        body_hash=hashlib.sha256(normalized.encode()).hexdigest(),
    )
