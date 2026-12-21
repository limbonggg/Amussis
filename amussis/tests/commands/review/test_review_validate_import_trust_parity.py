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


def _payload(root: Path, *, packet_sha: str, packet_hmac: str) -> Path:
    path = root / "issues.json"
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
                "provenance": {
                    "kind": "blind_review_batch_import",
                    "blind": True,
                    "runner": "claude",
                    "packet_sha256": packet_sha,
                    "packet_hmac": packet_hmac,
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def _run(root: Path, tmp_path: Path, mode: str, payload: Path):
    return run_cli(
        tmp_path,
        root,
        "review",
        mode,
        str(payload),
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
