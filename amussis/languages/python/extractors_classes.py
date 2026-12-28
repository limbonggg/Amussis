"""Class extraction helpers for Python structural analysis."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.source import find_py_files
from amussis.engine.detectors.base import ClassInfo, FunctionInfo
from amussis.languages.python.extractors_shared import find_block_end, read_file


def _decorator_base_name(decorator: str) -> str | None:
    """Return the right-most decorator name, stripping optional call args."""
    expr = decorator.strip()
    if "(" in expr:
        if not expr.endswith(")"):
            return None
        expr = expr.split("(", 1)[0].strip()
    if not expr:
        return None
    parts = expr.split(".")
    if not all(part.isidentifier() for part in parts):
        return None
    return parts[-1]


def extract_py_classes(path: Path) -> list[ClassInfo]:
    """Extract Python classes with method/attribute/base-class metrics (>=50 LOC)."""
    results = []
    for filepath in find_py_files(path):
        content = read_file(filepath)
        if content is None:
            continue
        results.extend(_extract_classes_from_file(filepath, content.splitlines()))
    return results


def _non_mixin_bases(bases: str) -> list[str]:
    base_list = (
        [base.strip() for base in bases.split(",") if base.strip()] if bases else []
    )
    return [
        base
        for base in base_list
        if not base.endswith("Mixin") and base not in ("object", "ABC")
    ]


@dataclass(frozen=True)
class _ClassBlock:
    filepath: str
    lines: list[str]
    start: int
    end: int
    name: str
    bases: str


def _build_class_info(block: _ClassBlock) -> ClassInfo:
    return ClassInfo(
        name=block.name,
        file=block.filepath,
        line=block.start + 1,
        loc=block.end - block.start,
        methods=_extract_methods(block.lines, block.start + 1, block.end),
        attributes=_extract_init_attributes(
            block.lines,
            block.start,
            block.end,
            dataclass_decorated=_has_dataclass_decorator(block.lines, block.start),
        ),
        base_classes=_non_mixin_bases(block.bases),
    )


def _extract_classes_from_file(filepath: str, lines: list[str]) -> list[ClassInfo]:
    """Extract ClassInfo objects from a single Python file."""
    results = []
    class_re = re.compile(r"^class\s+(\w+)\s*(?:\(([^)]*)\))?\s*:")

    index = 0
    while index < len(lines):
        match = class_re.match(lines[index])
        if not match:
            index += 1
            continue

        class_indent = len(lines[index]) - len(lines[index].lstrip())
        class_end = find_block_end(lines, index + 1, class_indent)
        if class_end - index >= 50:
            results.append(
                _build_class_info(
                    _ClassBlock(
                        filepath=filepath,
                        lines=lines,
                        start=index,
                        end=class_end,
                        name=match.group(1),
                        bases=match.group(2) or "",
                    )
                )
            )
        index = class_end

    return results


def _extract_methods(lines: list[str], start: int, end: int) -> list[FunctionInfo]:
    """Extract methods from a class body as FunctionInfo objects."""
    methods = []
    method_re = re.compile(r"^\s+(?:async\s+)?def\s+(\w+)")

    index = start
    while index < end:
        match = method_re.match(lines[index])
        if not match:
            index += 1
            continue

        method_indent = len(lines[index]) - len(lines[index].lstrip())
        method_start = index
        block_end = find_block_end(lines, index + 1, method_indent, limit=end)
        methods.append(
            FunctionInfo(
                name=match.group(1),
                file="",
                line=method_start + 1,
                end_line=block_end,
                loc=block_end - method_start,
                body="",
            )
        )
        index = block_end

    return methods


def _init_self_attributes(
    lines: list[str], class_start: int, class_end: int
) -> set[str]:
    attrs: set[str] = set()
    in_init = False
    init_indent = 0
    for idx in range(class_start, class_end):
        line = lines[idx]
        if re.match(r"def\s+__init__\s*\(", line.strip()):
            in_init = True
            init_indent = len(line) - len(line.lstrip())
            continue
        if not in_init:
            continue
        if line.strip() and len(line) - len(line.lstrip()) <= init_indent:
            in_init = False
            continue
        for attr_match in re.finditer(r"self\.(\w+)\s*=", line):
            attrs.add(attr_match.group(1))
    return attrs


def _dataclass_field_names(
    lines: list[str], class_start: int, class_end: int, class_indent: int
) -> set[str]:
    attrs: set[str] = set()
    class_field_re = re.compile(r"^\s*(\w+)\s*:\s*[^=].*$")
    for idx in range(class_start + 1, class_end):
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "@", "def ", "async def ")):
            continue
        if len(line) - len(line.lstrip()) != class_indent + 4:
            continue
        match = class_field_re.match(stripped)
        if match:
            attrs.add(match.group(1))
    return attrs


def _extract_init_attributes(
    lines: list[str],
    class_start: int,
    class_end: int,
    *,
    dataclass_decorated: bool = False,
) -> list[str]:
    """Extract self.x = ... attribute names from __init__."""
    attrs = _init_self_attributes(lines, class_start, class_end)
    if dataclass_decorated:
        class_indent = len(lines[class_start]) - len(lines[class_start].lstrip())
        attrs |= _dataclass_field_names(lines, class_start, class_end, class_indent)
    return sorted(attrs)


def _has_dataclass_decorator(lines: list[str], class_start: int) -> bool:
    """Check if the class has @dataclass / @dataclasses.dataclass decorator."""
    idx = class_start - 1
    while idx >= 0:
        stripped = lines[idx].strip()
        if not stripped:
            idx -= 1
            continue
        if not stripped.startswith("@"):
            break
        decorator = stripped[1:].split("#", 1)[0].strip()
        if _decorator_base_name(decorator) == "dataclass":
            return True
        idx -= 1
    return False


__all__ = ["extract_py_classes"]
