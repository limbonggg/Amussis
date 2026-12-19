"""Policy-as-code quality gate engine (pure stdlib + StateSnapshotView)."""

from __future__ import annotations

import json
import math
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.engine.contracts.state_boundary import StateSnapshotView

MAX_POLICY_BYTES = 1024 * 1024  # 1 MiB

_ALLOWED_POLICY_KEYS = (
    "min_strict_score",
    "min_objective_score",
    "max_t1_open",
    "max_total_open",
    "max_coverage_warnings",
)
_ALLOWED_POLICY_KEY_SET = frozenset(_ALLOWED_POLICY_KEYS)


def _parse_optional_score(raw: Mapping[str, Any], key: str) -> float | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Gate policy field '{key}' must be a finite number")
    try:
        parsed = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(
            f"Gate policy field '{key}' must be a finite number"
        ) from exc
    if not math.isfinite(parsed) or not (0.0 <= parsed <= 100.0):
        raise ValueError(
            f"Gate policy field '{key}' must be a finite number between 0.0 and 100.0"
        )
    return parsed


def _parse_optional_nonneg_int(raw: Mapping[str, Any], key: str) -> int | None:
    value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"Gate policy field '{key}' must be an integer")
    if value < 0:
        raise ValueError(f"Gate policy field '{key}' must be >= 0")
    return value


@dataclass(frozen=True, slots=True)
class GatePolicy:
    """Thresholds enforced by the policy-as-code quality gate."""

    min_strict_score: float | None = None
    min_objective_score: float | None = None
    max_t1_open: int | None = None
    max_total_open: int | None = None
    max_coverage_warnings: int | None = None

    def has_rules(self) -> bool:
        return any(
            v is not None
            for v in (
                self.min_strict_score,
                self.min_objective_score,
                self.max_t1_open,
                self.max_total_open,
                self.max_coverage_warnings,
            )
        )

    @classmethod
    def from_mapping(cls, raw: object) -> GatePolicy:
        if not isinstance(raw, Mapping):
            raise ValueError("Gate policy must be a mapping")
        unknown = sorted(str(k) for k in raw.keys() if k not in _ALLOWED_POLICY_KEY_SET)
        if unknown:
            allowed = ", ".join(_ALLOWED_POLICY_KEYS)
            raise ValueError(
                f"Unknown gate policy field(s): {', '.join(unknown)}. "
                f"Allowed keys: {allowed}"
            )
        return cls(
            min_strict_score=_parse_optional_score(raw, "min_strict_score"),
            min_objective_score=_parse_optional_score(raw, "min_objective_score"),
            max_t1_open=_parse_optional_nonneg_int(raw, "max_t1_open"),
            max_total_open=_parse_optional_nonneg_int(raw, "max_total_open"),
            max_coverage_warnings=_parse_optional_nonneg_int(
                raw, "max_coverage_warnings"
            ),
        )

    @classmethod
    def load_file(cls, path: Path) -> GatePolicy:
        st = path.stat()
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Gate policy path is not a regular file: {path}")
        size = st.st_size
        if size > MAX_POLICY_BYTES:
            raise ValueError(
                f"Gate policy file exceeds {MAX_POLICY_BYTES} bytes ({size} bytes)"
            )
        with path.open("rb") as fh:
            raw_bytes = fh.read(MAX_POLICY_BYTES + 1)
        if len(raw_bytes) > MAX_POLICY_BYTES:
            raise ValueError(f"Gate policy file exceeds {MAX_POLICY_BYTES} bytes")
        try:
            decoded = json.loads(raw_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError(f"Invalid gate policy JSON: {exc}") from exc
        if not isinstance(decoded, dict):
            raise ValueError("Gate policy file must contain a JSON object")
        return cls.from_mapping(decoded)


@dataclass(frozen=True, slots=True)
class GateCheckResult:
    """Evaluation outcome for a single configured gate rule."""

    rule: str
    passed: bool
    actual: float | int
    threshold: float | int
    message: str

    def to_dict(self) -> dict[str, object]:
        return {
            "rule": self.rule,
            "passed": self.passed,
            "actual": self.actual,
            "threshold": self.threshold,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class GateEvaluationResult:
    """Aggregate evaluation outcome across all configured gate rules."""

    passed: bool
    checks: tuple[GateCheckResult, ...]
    strict_score: float
    objective_score: float
    open_count: int
    t1_open_count: int
    coverage_warning_count: int

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "strict_score": self.strict_score,
            "objective_score": self.objective_score,
            "open_count": self.open_count,
            "t1_open_count": self.t1_open_count,
            "coverage_warning_count": self.coverage_warning_count,
            "checks": [check.to_dict() for check in self.checks],
        }


def _format_score_pair(actual: float, threshold: float) -> tuple[str, str]:
    actual_1f = f"{actual:.1f}"
    threshold_1f = f"{threshold:.1f}"
    if actual != threshold and actual_1f == threshold_1f:
        return f"{actual:.2f}", f"{threshold:.2f}"
    return actual_1f, threshold_1f


def _check_min(
    rule: str, actual: float, threshold: float
) -> GateCheckResult:
    passed = actual >= threshold
    op = ">=" if passed else "<"
    actual_s, threshold_s = _format_score_pair(actual, threshold)
    return GateCheckResult(
        rule=rule,
        passed=passed,
        actual=actual,
        threshold=threshold,
        message=f"{rule}: {actual_s} {op} {threshold_s}",
    )


def _check_max(
    rule: str, actual: int, threshold: int
) -> GateCheckResult:
    passed = actual <= threshold
    op = "<=" if passed else ">"
    return GateCheckResult(
        rule=rule,
        passed=passed,
        actual=actual,
        threshold=threshold,
        message=f"{rule}: {actual} {op} {threshold}",
    )


def evaluate_gate(
    snapshot: StateSnapshotView, policy: GatePolicy
) -> GateEvaluationResult:
    """Evaluate a frozen state snapshot against a quality gate policy."""
    open_items = snapshot.open_items()
    open_count = len(open_items)
    t1_open_count = sum(1 for item in open_items if item.tier == 1)
    coverage_warning_count = len(snapshot.coverage_warnings())
    strict_score = snapshot.strict_score
    objective_score = snapshot.objective_score

    checks: list[GateCheckResult] = []
    has_scan_evidence = snapshot.scan_count > 0 or bool(snapshot.work_items)
    if policy.has_rules() and not has_scan_evidence:
        checks.append(
            GateCheckResult(
                rule="scan_evidence",
                passed=False,
                actual=0,
                threshold=1,
                message=(
                    "scan_evidence: no completed scan state available; "
                    "run amussis scan before evaluating the gate"
                ),
            )
        )
    if policy.min_strict_score is not None:
        checks.append(
            _check_min("min_strict_score", strict_score, policy.min_strict_score)
        )
    if policy.min_objective_score is not None:
        checks.append(
            _check_min(
                "min_objective_score", objective_score, policy.min_objective_score
            )
        )
    if policy.max_t1_open is not None:
        checks.append(_check_max("max_t1_open", t1_open_count, policy.max_t1_open))
    if policy.max_total_open is not None:
        checks.append(_check_max("max_total_open", open_count, policy.max_total_open))
    if policy.max_coverage_warnings is not None:
        checks.append(
            _check_max(
                "max_coverage_warnings",
                coverage_warning_count,
                policy.max_coverage_warnings,
            )
        )

    check_tuple = tuple(checks)
    return GateEvaluationResult(
        passed=bool(check_tuple) and all(c.passed for c in check_tuple),
        checks=check_tuple,
        strict_score=strict_score,
        objective_score=objective_score,
        open_count=open_count,
        t1_open_count=t1_open_count,
        coverage_warning_count=coverage_warning_count,
    )


__all__ = [
    "GateCheckResult",
    "GateEvaluationResult",
    "GatePolicy",
    "MAX_POLICY_BYTES",
    "evaluate_gate",
]
