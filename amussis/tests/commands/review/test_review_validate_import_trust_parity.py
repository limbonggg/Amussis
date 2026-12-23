"""``--validate-import`` must run the same trust-mode policy as ``--import``.

Pre-flight exists to answer "would this import be accepted?" without mutating
state. It validated the payload and the HMAC/dimension contract but skipped
the trust-mode policy, so a retrospective packet that ``--import
--attested-external`` refuses with "carried retrospective history" was
reported as a pass. Both doors now share one load+policy path.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path

from amussis.engine.plan_state import WORKFLOW_IMPORT_SCORES_ID
from amussis.state_io import empty_state
from amussis.tests._cli_harness import run_cli, write_tree

_ANCHOR_KEY = "k" * 32
_ATTEST = (
    "I validated this review against the retained blind packet and its "
    "provenance before importing the scores."
)


def _project(tmp_path: Path) -> Path:
    return write_tree(
        tmp_path / "project",
        {"src/sample.py": "def answer():\n    return 42\n"},
    )


def _retained_packet(root: Path, packet: dict) -> tuple[str, str]:
    """Write *packet* as a retained blind packet; return (sha256, hmac)."""
    packet_dir = root / ".amussis" / "review_packets"
    packet_dir.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(packet, indent=2) + "\n").encode("utf-8")
    (packet_dir / "review_packet_blind_20261221_000000_abcd1234.json").write_bytes(
        data
    )
    return (
        hashlib.sha256(data).hexdigest(),
        hmac.new(_ANCHOR_KEY.encode(), data, hashlib.sha256).hexdigest(),
    )


def _payload(
    root: Path,
    *,
    packet_sha: str,
    packet_hmac: str,
    session_baseline: dict | None = None,
) -> Path:
    path = root / "issues.json"
    provenance = {
        "kind": "blind_review_batch_import",
        "blind": True,
        "runner": "claude",
        "packet_sha256": packet_sha,
        "packet_hmac": packet_hmac,
    }
    if session_baseline is not None:
        provenance["session_baseline"] = session_baseline
    path.write_text(
        json.dumps(
            {
                "issues": [],
                "assessments": {"naming_quality": 100},
                "dimension_judgment": {
                    "naming_quality": {
                        "dimension_character": "clean",
                        "score_rationale": "evidence based fixture",
                    }
                },
                "dimension_notes": {
                    "naming_quality": {
                        "issues_preventing_higher_score": "residual debt"
                    }
                },
                "provenance": provenance,
            }
        ),
        encoding="utf-8",
    )
    return path


def _write_state(root: Path, state: dict) -> Path:
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_path = state_dir / "state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return state_path


def _run(
    root: Path,
    tmp_path: Path,
    mode: str,
    payload: Path,
    *,
    state_file: Path | None = None,
):
    extra = ("--state", str(state_file)) if state_file is not None else ()
    return run_cli(
        tmp_path,
        root,
        "review",
        mode,
        str(payload),
        *extra,
        "--attested-external",
        "--attest",
        _ATTEST,
        anchor_key=_ANCHOR_KEY,
    )


def test_validate_import_refuses_the_retrospective_packet_import_refuses(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    packet_sha, packet_hmac = _retained_packet(
        root,
        {
            "command": "review",
            "dimensions": ["naming_quality"],
            "retrospective_context": True,
        },
    )
    payload = _payload(root, packet_sha=packet_sha, packet_hmac=packet_hmac)

    imported = _run(root, tmp_path, "--import", payload)
    validated = _run(root, tmp_path, "--validate-import", payload)

    assert imported.returncode == 2, imported.stdout + imported.stderr
    assert "carried retrospective history" in imported.stderr
    assert validated.returncode == 2, validated.stdout + validated.stderr
    assert "carried retrospective history" in validated.stderr
    assert "Import payload validation passed" not in validated.stdout


def test_validate_import_still_passes_a_blind_packet(tmp_path: Path) -> None:
    root = _project(tmp_path)
    packet_sha, packet_hmac = _retained_packet(
        root,
        {"command": "review", "dimensions": ["naming_quality"]},
    )
    payload = _payload(root, packet_sha=packet_sha, packet_hmac=packet_hmac)

    validated = _run(root, tmp_path, "--validate-import", payload)

    assert validated.returncode == 0, validated.stdout + validated.stderr
    assert "Import payload validation passed" in validated.stdout


def test_validate_import_refuses_the_drifted_payload_import_refuses(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    packet_sha, packet_hmac = _retained_packet(
        root,
        {"command": "review", "dimensions": ["naming_quality"]},
    )
    state = empty_state()
    state["scan_metadata"] = {
        "python": {
            "scan_path": ".",
            "scan_count": 3,
            "last_scan": "2026-12-21T00:00:00+00:00",
        }
    }
    state_file = _write_state(root, state)
    payload = _payload(
        root,
        packet_sha=packet_sha,
        packet_hmac=packet_hmac,
        session_baseline={"scan_count": 2},
    )
    before = state_file.read_bytes()

    imported = _run(root, tmp_path, "--import", payload)
    validated = _run(root, tmp_path, "--validate-import", payload)

    assert imported.returncode == 2, imported.stdout + imported.stderr
    assert "session baseline drift detected" in imported.stderr
    assert validated.returncode == 2, validated.stdout + validated.stderr
    assert "session baseline drift detected" in validated.stderr
    assert "Import payload validation passed" not in validated.stdout
    assert state_file.read_bytes() == before


def test_validate_import_uses_explicit_state_for_drift_context(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    packet_sha, packet_hmac = _retained_packet(
        root,
        {"command": "review", "dimensions": ["naming_quality"]},
    )
    state = empty_state()
    state["scan_metadata"] = {
        "python": {
            "scan_path": ".",
            "scan_count": 3,
            "last_scan": "2026-12-21T00:00:00+00:00",
        }
    }
    state_file = root / ".amussis" / "custom-state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    payload = _payload(
        root,
        packet_sha=packet_sha,
        packet_hmac=packet_hmac,
        session_baseline={"scan_count": 2},
    )

    imported = _run(
        root, tmp_path, "--import", payload, state_file=state_file
    )
    validated = _run(
        root, tmp_path, "--validate-import", payload, state_file=state_file
    )

    assert imported.returncode == 2, imported.stdout + imported.stderr
    assert "session baseline drift detected" in imported.stderr
    assert validated.returncode == 2, validated.stdout + validated.stderr
    assert "session baseline drift detected" in validated.stderr
    assert "Import payload validation passed" not in validated.stdout


def test_validate_import_refuses_mismatched_pending_scores_import_refuses(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    packet_sha, packet_hmac = _retained_packet(
        root,
        {"command": "review", "dimensions": ["naming_quality"]},
    )
    state = empty_state()
    state["plan"]["queue_order"] = [WORKFLOW_IMPORT_SCORES_ID]
    state["plan"]["refresh_state"] = {
        "pending_import_scores": {
            "timestamp": "2026-12-21T00:00:00+00:00",
            "import_file": str(root / "other-issues.json"),
            "normalized_import_file": str(
                (root / "other-issues.json").resolve()
            ),
            "packet_sha256": "expected-sha",
        }
    }
    state_file = _write_state(root, state)
    payload = _payload(root, packet_sha=packet_sha, packet_hmac=packet_hmac)
    before = state_file.read_bytes()

    imported = _run(root, tmp_path, "--import", payload)
    validated = _run(root, tmp_path, "--validate-import", payload)

    assert imported.returncode == 3, imported.stdout + imported.stderr
    assert "bound to a different review batch" in imported.stderr
    assert validated.returncode == 3, validated.stdout + validated.stderr
    assert "bound to a different review batch" in validated.stderr
    assert "Import payload validation passed" not in validated.stdout
    assert state_file.read_bytes() == before


def test_sibling_full_packet_cannot_override_retained_blind_packet(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    packet_sha, packet_hmac = _retained_packet(
        root,
        {
            "command": "review",
            "dimensions": ["naming_quality"],
            "retrospective_context": True,
        },
    )
    packet_dir = root / ".amussis" / "review_packets"
    (packet_dir / "holistic_packet_20261221_000000_abcd1234.json").write_text(
        json.dumps({"command": "review", "dimensions": ["naming_quality"]}),
        encoding="utf-8",
    )
    payload = _payload(root, packet_sha=packet_sha, packet_hmac=packet_hmac)

    imported = _run(root, tmp_path, "--import", payload)
    validated = _run(root, tmp_path, "--validate-import", payload)

    assert imported.returncode == 2, imported.stdout + imported.stderr
    assert "carried retrospective history" in imported.stderr
    assert validated.returncode == 2, validated.stdout + validated.stderr
    assert "carried retrospective history" in validated.stderr
    assert "Import payload validation passed" not in validated.stdout
