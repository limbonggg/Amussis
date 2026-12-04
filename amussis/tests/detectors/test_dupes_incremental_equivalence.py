"""Incremental near-pass parity and candidate-scope guards for dupes detection."""

from __future__ import annotations

import hashlib

import amussis.engine.detectors.dupes as dupes_mod
from amussis.engine.detectors.base import FunctionInfo
from amussis.engine.detectors.dupes import detect_duplicates


def _make_fn(name: str, file: str, lines: list[str]) -> FunctionInfo:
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


def _body(prefix: str, *, mutate: tuple[int, str] | None = None) -> list[str]:
    lines = [f"{prefix}_line_{index}" for index in range(20)]
    if mutate is not None:
        index, replacement = mutate
        lines[index] = replacement
    return lines


def _fixtures() -> list[FunctionInfo]:
    functions = [
        _make_fn("alpha_a", "a.py", _body("alpha")),
        _make_fn(
            "alpha_b",
            "b.py",
            _body("alpha", mutate=(19, "alpha_line_19_other")),
        ),
        _make_fn("beta_a", "e.py", _body("beta")),
        _make_fn(
            "beta_b",
            "f.py",
            _body("beta", mutate=(19, "beta_line_19_other")),
        ),
        _make_fn("exact_a", "c.py", _body("exact")),
        _make_fn("exact_b", "d.py", _body("exact")),
    ]
    functions.extend(
        _make_fn(f"filler_{index}", f"f{index}.py", _body(f"filler_{index}"))
        for index in range(36)
    )
    return functions


def test_incremental_entries_match_full_scan_after_one_body_change() -> None:
    functions = _fixtures()
    cache: dict[str, object] = {}
    seeded_entries, _ = detect_duplicates(functions, threshold=0.8, cache=cache)
    assert seeded_entries

    functions[0] = _make_fn(
        "alpha_a",
        "a.py",
        _body("alpha", mutate=(18, "alpha_line_18_other")),
    )

    full_entries, full_total = detect_duplicates(functions, threshold=0.8)
    incremental_entries, incremental_total = detect_duplicates(
        functions, threshold=0.8, cache=cache
    )

    assert incremental_total == full_total == len(functions)
    assert incremental_entries == full_entries
    assert {entry["kind"] for entry in incremental_entries} == {
        "exact",
        "near-duplicate",
    }


def test_incremental_near_pass_keys_only_active_pairs(monkeypatch) -> None:
    functions = _fixtures()
    cache: dict[str, object] = {}
    detect_duplicates(functions, threshold=0.8, cache=cache)
    functions[0] = _make_fn(
        "alpha_a",
        "a.py",
        _body("alpha", mutate=(18, "alpha_line_18_other")),
    )

    real_pair_key = dupes_mod._pair_key
    calls = {"count": 0}

    def _counting_pair_key(fn_a: FunctionInfo, fn_b: FunctionInfo):
        calls["count"] += 1
        return real_pair_key(fn_a, fn_b)

    monkeypatch.setattr(dupes_mod, "_pair_key", _counting_pair_key)
    detect_duplicates(functions, threshold=0.8, cache=cache)

    # One changed function must not enumerate the whole O(n^2) pair space.
    assert calls["count"] < 5 * len(functions)
