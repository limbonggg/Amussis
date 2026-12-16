"""Semantic signature-shape regressions for signature variance detection."""

from __future__ import annotations

import pytest

from amussis.engine.detectors.base import FunctionInfo
from amussis.engine.detectors.signature import detect_signature_variance


def _fn(
    name: str,
    file: str,
    params: list[str] | None = None,
    *,
    return_annotation: str | None = None,
) -> FunctionInfo:
    return FunctionInfo(
        name=name,
        file=file,
        line=1,
        end_line=6,
        loc=5,
        body="pass",
        params=params or [],
        return_annotation=return_annotation,
    )


def _detect(*param_sets: list[str], return_annotation: str | None = None):
    functions = [
        _fn(f"do_work", f"mod_{index}.py", params, return_annotation=return_annotation)
        for index, params in enumerate(param_sets)
    ]
    return detect_signature_variance(functions)


def test_renamed_plain_params_with_same_arity_are_not_flagged() -> None:
    entries, total = _detect(
        ["payload", "strict"],
        ["data", "retry"],
        ["request", "enabled"],
    )

    assert total == 3
    assert entries == []


def test_renamed_typed_params_with_same_shape_are_not_flagged() -> None:
    entries, _ = _detect(
        ["payload: str", "retries: int = 3", "flag: bool"],
        ["data: str", "attempts: int = 3", "enabled: bool"],
        ["body: str", "count: int = 3", "active: bool"],
    )

    assert entries == []


def test_renamed_keyword_only_params_with_same_shape_are_not_flagged() -> None:
    entries, _ = _detect(
        ["payload: str", "*", "retries: int"],
        ["data: str", "*", "attempts: int"],
        ["body: str", "*", "count: int"],
    )

    assert entries == []


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (["data"], ["data", "extra"]),
        (["data: str"], ["data: int"]),
        (["data: int = 0"], ["data: int = 1"]),
        (["data: int"], ["data: int = 0"]),
        (["data?: string"], ["data: string"]),
        (["data", "*", "strict"], ["data", "strict"]),
        (["*args"], ["value"]),
        (["**kwargs"], ["value"]),
    ],
)
def test_real_signature_shape_changes_still_flag(
    left: list[str], right: list[str]
) -> None:
    entries, _ = _detect(left, left, right)

    assert len(entries) == 1
    entry = entries[0]
    assert entry["has_param_variance"] is True
    assert entry["signature_count"] == 2


def test_default_whitespace_is_normalized() -> None:
    entries, _ = _detect(
        ["data: dict[str, int] = {'a': 1}"],
        ["payload: dict[str, int] = {'a': 1}"],
        ["input: dict[str, int] = {'a': 1}"],
    )
    assert entries == []


def test_return_annotation_whitespace_is_normalized() -> None:
    functions = [
        _fn("load", f"mod_{index}.py", ["path: str"], return_annotation=annotation)
        for index, annotation in enumerate(
            ["list[str]", "list[ str ]", "list[  str]"]
        )
    ]
    entries, _ = detect_signature_variance(functions)
    assert entries == []


def test_rich_receiver_param_is_ignored_like_bare_self() -> None:
    entries, _ = _detect(
        ["self: Service", "payload: str"],
        ["self", "data: str"],
        ["cls: type[Service]", "body: str"],
    )

    assert entries == []
