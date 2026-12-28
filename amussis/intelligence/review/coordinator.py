"""Session-baseline coordination helpers for external review submit guards."""

from __future__ import annotations

import json
import subprocess  # nosec
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.git_context import read_only_git_argv
from amussis.base.process_runner import run_bounded
from amussis.engine.contracts.state_reads import scan_count_total
from amussis.intelligence.review.blind_packet import build_blind_packet

#: Finite timeout for the baseline git probes (matches the git
#: observation precedent in ``base/git_context``).
_GIT_BASELINE_TIMEOUT_SECONDS = 5


def _stable_json_sha256(payload: Any) -> str:
    serialized = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return sha256(serialized.encode("utf-8")).hexdigest()


def _coerce_scan_count(state: Mapping[str, Any]) -> int:
    return scan_count_total(state) or 0


def state_sha256(state: Mapping[str, Any]) -> str:
    """Return a stable content hash for current persisted state payload."""
    return _stable_json_sha256(state)


def blind_packet_semantic_sha256(packet: Mapping[str, Any]) -> str:
    """Return stable semantic hash of blind packet content."""
    blind_packet = build_blind_packet(dict(packet))
    return _stable_json_sha256(blind_packet)


def _output_truncated(proc: Any) -> bool:
    """True when a runner result was cut at its output cap."""
    return bool(getattr(proc, "output_truncated", False) or getattr(proc, "truncated", False))


def git_baseline(
    project_root: Path,
    *,
    subprocess_run=run_bounded,
) -> tuple[str | None, str | None]:
    """Return (git_head, git_status_sha256) or (None, None) outside git repos.

    ``git_status_sha256`` is always ``None``: working-tree status is
    *not measured*, because ``git status`` can execute a repo-defined
    clean filter named by ``$GIT_DIR/info/attributes``, which no
    config override disables. ``None`` here means unknown, never a
    clean-tree hash (empty status text is never hashed).

    ``git`` is resolved outside *project_root* first: a repo-local
    executable (or a ``PATH`` entry inside the tree) is never run,
    and a missing/untrusted executable degrades to ``(None, None)``
    exactly like missing git. The probe runs through the bounded
    runner seam (*subprocess_run*, ``subprocess.run``-shaped kwargs)
    with a finite timeout; timeouts and cap-truncated output also
    degrade to ``(None, None)`` rather than feeding a partial
    observation. A valid HEAD with unmeasured status returns
    ``(head, None)``.
    """
    git_path = resolve_tool_path("git", project_root)
    if git_path is None:
        return None, None
    try:
        head_proc = subprocess_run(
            prepare_spawn_command(
                read_only_git_argv(
                    git_path, "-C", str(project_root), "rev-parse", "HEAD"
                )
            ),
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_BASELINE_TIMEOUT_SECONDS,
            env=build_child_env(),
        )
    except (OSError, subprocess.TimeoutExpired, UnsafeToolInvocationError):
        return None, None
    if head_proc.returncode != 0 or _output_truncated(head_proc):
        return None, None
    head = (head_proc.stdout or "").strip() or None
    if head is None:
        return None, None
    return head, None


def build_review_session_baseline(
    *,
    state: Mapping[str, Any],
    packet: Mapping[str, Any],
    project_root: Path,
) -> dict[str, Any]:
    """Capture baseline fingerprints used to reject stale external submits."""
    git_head, git_status_sha256 = git_baseline(project_root)
    return {
        "scan_count": _coerce_scan_count(state),
        "state_sha256": state_sha256(state),
        "blind_packet_semantic_sha256": blind_packet_semantic_sha256(packet),
        "git_head": git_head,
        "git_status_sha256": git_status_sha256,
    }


def evaluate_session_baseline_drift(
    *,
    expected: Mapping[str, Any],
    state: Mapping[str, Any],
    packet: Mapping[str, Any],
    project_root: Path,
    subprocess_run=run_bounded,
) -> list[str]:
    """Return human-readable mismatch reasons when current baseline drifted."""
    reasons: list[str] = []
    reason = _scan_count_drift_reason(expected, state)
    if reason:
        reasons.append(reason)
    reason = _state_hash_drift_reason(expected, state)
    if reason:
        reasons.append(reason)
    reason = _packet_hash_drift_reason(expected, packet)
    if reason:
        reasons.append(reason)
    reasons.extend(
        _git_drift_reasons(
            expected,
            project_root=project_root,
            subprocess_run=subprocess_run,
        )
    )
    return reasons


def _scan_count_drift_reason(
    expected: Mapping[str, Any],
    state: Mapping[str, Any],
) -> str | None:
    expected_scan = expected.get("scan_count")
    if not isinstance(expected_scan, int) or isinstance(expected_scan, bool):
        return None
    observed_scan = _coerce_scan_count(state)
    if observed_scan == expected_scan:
        return None
    return f"scan_count changed (session {expected_scan}, current {observed_scan})"


def _state_hash_drift_reason(
    expected: Mapping[str, Any],
    state: Mapping[str, Any],
) -> str | None:
    expected_state = str(expected.get("state_sha256", "")).strip()
    if not expected_state:
        return None
    observed_state = state_sha256(state)
    if observed_state == expected_state:
        return None
    return "state hash changed"


def _packet_hash_drift_reason(
    expected: Mapping[str, Any],
    packet: Mapping[str, Any],
) -> str | None:
    expected_packet = str(expected.get("blind_packet_semantic_sha256", "")).strip()
    if not expected_packet:
        return None
    observed_packet = blind_packet_semantic_sha256(packet)
    if observed_packet == expected_packet:
        return None
    return "review packet content changed"


def _expected_git_value(raw: object) -> str:
    # ``None`` (JSON null) is unknown, not a value: ``str(None)`` would
    # fabricate the literal head/status ``"None"`` and compare against
    # a later observation. Non-string/missing expected values skip
    # their comparison entirely.
    return raw.strip() if isinstance(raw, str) else ""


def _git_drift_reason(
    expected: str,
    observed: str | None,
    message: str,
) -> str | None:
    if expected and observed and observed != expected:
        return message
    return None


def _git_drift_reasons(
    expected: Mapping[str, Any],
    *,
    project_root: Path,
    subprocess_run,
) -> list[str]:
    expected_head = _expected_git_value(expected.get("git_head"))
    expected_status = _expected_git_value(expected.get("git_status_sha256"))
    if not (expected_head or expected_status):
        return []
    observed_head, observed_status = git_baseline(
        project_root,
        subprocess_run=subprocess_run,
    )
    reasons: list[str] = []
    for reason in (
        _git_drift_reason(expected_head, observed_head, "git HEAD changed"),
        _git_drift_reason(
            expected_status,
            observed_status,
            "git working tree status changed",
        ),
    ):
        if reason is not None:
            reasons.append(reason)
    return reasons


__all__ = [
    "blind_packet_semantic_sha256",
    "build_review_session_baseline",
    "evaluate_session_baseline_drift",
    "state_sha256",
]
