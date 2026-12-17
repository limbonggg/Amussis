"""End-to-end regressions for measurable review evidence packets.

These tests drive ``python -m amussis`` in throwaway projects because the
original defects lived across the scan/prepare/import artifact boundary, not
in any one helper. No test scans the repository checkout.
"""

from __future__ import annotations

import hashlib
import hmac as hmac_mod
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]


def _cli_env(
    root: Path,
    tmp_path: Path,
    *,
    pin_root: bool = True,
    anchor_key: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
        "AMUSSIS_REVIEW_ANCHOR_KEY",
    ):
        env.pop(key, None)
    if anchor_key is not None:
        env["AMUSSIS_REVIEW_ANCHOR_KEY"] = anchor_key
    if pin_root:
        env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_cli(
    tmp_path: Path,
    root: Path,
    *args: str,
    cwd: Path | None = None,
    pin_root: bool = True,
    anchor_key: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=cwd or root,
        env=_cli_env(root, tmp_path, pin_root=pin_root, anchor_key=anchor_key),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    return root


def _scan(tmp_path: Path, root: Path, scan_path: str = ".") -> None:
    result = _run_cli(
        tmp_path,
        root,
        "scan",
        "--path",
        scan_path,
        "--no-badge",
        "--skip-slow",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _prepare(
    tmp_path: Path,
    root: Path,
    *extra: str,
    cwd: Path | None = None,
    pin_root: bool = True,
    anchor_key: str | None = None,
) -> subprocess.CompletedProcess[str]:
    result = _run_cli(
        tmp_path,
        root,
        "review",
        "--prepare",
        *extra,
        cwd=cwd,
        pin_root=pin_root,
        anchor_key=anchor_key,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def _query(root: Path) -> dict:
    return json.loads((root / ".amussis" / "query.json").read_text(encoding="utf-8"))


def _state(root: Path) -> dict:
    return json.loads(
        (root / ".amussis" / "state.json").read_text(encoding="utf-8")
    )


def _batch(query: dict, dimension: str) -> dict:
    batches = query["investigation_batches"]
    exact = [b for b in batches if b.get("dimensions") == [dimension]]
    if exact:
        return exact[0]
    # Merged family batch: dimensions sharing a collector family consolidate
    # into one batch, so fall back to the scoped family batch (never the
    # full sweep, which also lists every dimension).
    return next(
        batch
        for batch in batches
        if dimension in (batch.get("dimensions") or [])
        and "evidence_scope" not in batch
    )


def _dimension_evidence(query: dict, dimension: str) -> list:
    batch = _batch(query, dimension)
    by_dimension = batch.get("evidence_by_dimension")
    if isinstance(by_dimension, dict) and dimension in by_dimension:
        return by_dimension[dimension]
    return batch["evidence_files"]


def _write_payload(
    root: Path,
    *,
    name: str,
    files_read: list[str],
    packet_sha256: str | None,
    dimension: str = "mid_level_elegance",
) -> Path:
    payload = {
        "issues": [],
        "dimension_coverage": {dimension: {"files_read": files_read}},
    }
    if packet_sha256 is not None:
        payload["reviewed_packet"] = {"packet_sha256": packet_sha256}
    path = root / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _import(
    tmp_path: Path,
    root: Path,
    payload: Path,
    *extra: str,
    anchor_key: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return _run_cli(
        tmp_path,
        root,
        "review",
        "--import",
        str(payload),
        *extra,
        anchor_key=anchor_key,
    )


def test_prepare_from_project_subdirectory_uses_project_root_evidence(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    state_file = root / ".amussis" / "state.json"

    # Match the supported invocation shape exactly: the operator is standing in
    # src/, while --state identifies the project whose root anchors discovery keys.
    result = _prepare(
        tmp_path,
        root,
        "--state",
        str(state_file),
        "--dimensions",
        "mid_level_elegance",
        cwd=root / "src",
        pin_root=False,
    )

    assert result.returncode == 0
    batch = _batch(_query(root), "mid_level_elegance")
    assert batch["evidence_files"] == ["src/real.py"]
    assert "src/src/real.py" not in json.dumps(batch)
    assert not any(path.startswith("../") for path in batch["evidence_files"])


def test_scan_subdirectory_sibling_and_nested_error_evidence_are_canonical(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    pkg = root / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "a.py").write_text(
        "import os\ntry:\n    pass\nexcept ValueError:\n    raise ValueError\n",
        encoding="utf-8",
    )
    (pkg / "b.py").write_text(
        "import os\ndef missing():\n    return None\n",
        encoding="utf-8",
    )
    (pkg / "c.py").write_text("Result = int\n", encoding="utf-8")
    _scan(tmp_path, root, "src")

    _prepare(
        tmp_path,
        root,
        "--path",
        "src",
        "--dimensions",
        "convention_outlier,error_consistency",
    )

    query = _query(root)
    for dimension in ("convention_outlier", "error_consistency"):
        evidence = _dimension_evidence(query, dimension)
        assert "src/pkg/c.py" in evidence
        assert "pkg/c.py" not in evidence
        assert all(not path.startswith("../") for path in evidence)
        assert all(not Path(path).is_absolute() for path in evidence)


def test_symlink_escape_never_enters_prepare_evidence_or_imported_state(
    tmp_path: Path,
) -> None:
    # A real in-project file keeps the prepare valid; the symlink itself is
    # outside the reviewable project contents and must not become evidence.
    root = _project(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("open(__file__).close()\n", encoding="utf-8")
    (root / "src" / "link.py").symlink_to(outside)
    (root / "src" / "real.py").write_text("VALUE = 1\n", encoding="utf-8")
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")

    query = _query(root)
    evidence = _batch(query, "mid_level_elegance")["evidence_files"]
    assert "../outside.py" not in evidence
    assert "src/link.py" not in evidence
    assert all(not path.startswith("../") for path in evidence)

    packet_sha = query["blind_packet_sha256"]
    malicious = _write_payload(
        root,
        name="malicious.json",
        files_read=["../outside.py"],
        packet_sha256=packet_sha,
    )
    refused = _import(tmp_path, root, malicious)
    assert refused.returncode == 2, refused.stdout + refused.stderr

    honest_empty = _write_payload(
        root,
        name="honest-empty.json",
        files_read=[],
        packet_sha256=packet_sha,
    )
    imported = _import(tmp_path, root, honest_empty)
    assert imported.returncode == 0, imported.stdout + imported.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == []
    assert entry["files_expected"] == 0
    assert "../outside.py" not in json.dumps(entry)


def test_dry_run_preserves_packet_and_real_import_freezes_expected(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    query_path = root / ".amussis" / "query.json"
    packet_bytes = query_path.read_bytes()
    packet_sha = _query(root)["blind_packet_sha256"]
    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/real.py"],
        packet_sha256=packet_sha,
    )

    dry_run = _import(tmp_path, root, payload, "--dry-run")
    assert dry_run.returncode == 0, dry_run.stdout + dry_run.stderr
    assert query_path.read_bytes() == packet_bytes

    real = _import(tmp_path, root, payload)
    assert real.returncode == 0, real.stdout + real.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == ["src/real.py"]
    assert entry["files_expected"] == 1


def test_importing_packet_a_after_packet_b_prepared_joins_packet_a(
    tmp_path: Path,
) -> None:
    """A superseded packet still joins: binding is exact-packet, not latest-packet.

    Packet A's immutable blind snapshot is retained under
    ``.amussis/review_packets`` even after packet B supersedes it in
    ``query.json``. The reviewer who honestly read packet A is therefore
    measured against packet A's reading list -- measuring them against packet
    B (or discarding the measurement as stale) would both misreport what
    actually happened: the payload names exactly which bytes were reviewed,
    and those bytes still exist, so the join is exact rather than global.
    """
    root = _project(tmp_path)
    a_file = root / "src" / "a.py"
    b_file = root / "src" / "b.py"
    a_file.write_text("open(__file__).close()\n", encoding="utf-8")
    b_file.write_text("VALUE = 1\n", encoding="utf-8")
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet_a = _query(root)
    packet_a_sha = packet_a["blind_packet_sha256"]
    assert _batch(packet_a, "mid_level_elegance")["evidence_files"] == ["src/a.py"]

    # Move the signal and supersede query.json with packet B.
    a_file.write_text("VALUE = 1\n", encoding="utf-8")
    b_file.write_text("open(__file__).close()\n", encoding="utf-8")
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet_b = _query(root)
    assert packet_b["blind_packet_sha256"] != packet_a_sha
    assert _batch(packet_b, "mid_level_elegance")["evidence_files"] == ["src/b.py"]

    payload = _write_payload(
        root,
        name="review-a.json",
        files_read=["src/a.py"],
        packet_sha256=packet_a_sha,
    )
    result = _import(tmp_path, root, payload)

    assert result.returncode == 0, result.stdout + result.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["files_read"] == ["src/a.py"]
    assert entry["expected_evidence_files"] == ["src/a.py"]
    assert entry["files_expected"] == 1


def test_status_between_prepare_and_import_preserves_the_evidence_join(
    tmp_path: Path,
) -> None:
    """An everyday read-only command must not erase the join."""
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet_sha = _query(root)["blind_packet_sha256"]

    status = _run_cli(tmp_path, root, "status")
    assert status.returncode == 0, status.stdout + status.stderr
    assert "investigation_batches" not in json.dumps(_query(root))

    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/real.py"],
        packet_sha256=packet_sha,
    )
    result = _import(tmp_path, root, payload)

    assert result.returncode == 0, result.stdout + result.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == ["src/real.py"]
    assert entry["files_expected"] == 1


def test_next_and_gated_scan_between_prepare_and_import_preserve_the_join(
    tmp_path: Path,
) -> None:
    """Query-writing commands interposed in the workflow must not erase it.

    ``next`` rewrites ``query.json`` outright; a mid-review rescan is
    queue-safe -- it runs, and the running scan must leave the join intact.
    """
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet_sha = _query(root)["blind_packet_sha256"]

    nxt = _run_cli(tmp_path, root, "next")
    assert nxt.returncode == 0, nxt.stdout + nxt.stderr
    assert _query(root)["command"] == "next"
    rescan = _run_cli(tmp_path, root, "scan", "--path", ".", "--no-badge", "--skip-slow")
    assert rescan.returncode == 0, rescan.stdout + rescan.stderr

    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/real.py"],
        packet_sha256=packet_sha,
    )
    result = _import(tmp_path, root, payload)

    assert result.returncode == 0, result.stdout + result.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == ["src/real.py"]
    assert entry["files_expected"] == 1


def test_second_import_of_same_payload_still_joins_after_outcome_rewrite(
    tmp_path: Path,
) -> None:
    """The import itself rewrites query.json; reimport must be idempotent."""
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet_sha = _query(root)["blind_packet_sha256"]
    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/real.py"],
        packet_sha256=packet_sha,
    )

    first = _import(tmp_path, root, payload)
    assert first.returncode == 0, first.stdout + first.stderr
    second = _import(tmp_path, root, payload)
    assert second.returncode == 0, second.stdout + second.stderr

    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == ["src/real.py"]
    assert entry["files_expected"] == 1


def _ts_project(tmp_path: Path) -> Path:
    root = tmp_path / "tsproject"
    (root / "src").mkdir(parents=True)
    (root / "package.json").write_text(
        json.dumps({"name": "probe", "version": "1.0.0"}) + "\n", encoding="utf-8"
    )
    (root / "src" / "api.ts").write_text(
        "export function syncHandler(): void {}\n"
        "export async function asyncHandler(): Promise<void> {}\n",
        encoding="utf-8",
    )
    return root


def test_typescript_prepare_from_subdirectory_emits_canonical_evidence(
    tmp_path: Path,
) -> None:
    """Discovery keys are project-rooted even when the operator stands in src/.

    A cwd-anchored key would read ``api.ts`` here; the frozen evidence must be
    the canonical project-rooted ``src/api.ts`` or the measured coverage ratio
    silently omits the file the reviewer was told to read.
    """
    root = _ts_project(tmp_path)
    _scan(tmp_path, root)
    state_file = root / ".amussis" / "state.json"

    result = _prepare(
        tmp_path,
        root,
        "--state",
        str(state_file),
        "--dimensions",
        "api_surface_coherence",
        cwd=root / "src",
        pin_root=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    query = _query(root)
    batch = _batch(query, "api_surface_coherence")
    assert "src/api.ts" in batch["evidence_files"]
    assert "api.ts" not in batch["evidence_files"]
    assert query["holistic_context"]["api_surface"]["sync_async_mix"] == [
        "src/api.ts"
    ]


def test_symlink_alias_files_read_matches_frozen_evidence_end_to_end(
    tmp_path: Path,
) -> None:
    """Spelling the symlink measures as reading the real file."""
    root = _project(tmp_path)
    real = root / "src" / "real.py"
    real.write_text("open(__file__).close()\n", encoding="utf-8")
    (root / "src" / "link.py").symlink_to(real)
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet = _query(root)
    assert _batch(packet, "mid_level_elegance")["evidence_files"] == ["src/real.py"]

    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/link.py", "src//real.py"],
        packet_sha256=packet["blind_packet_sha256"],
    )
    result = _import(tmp_path, root, payload)

    assert result.returncode == 0, result.stdout + result.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["files_read"] == ["src/real.py"]
    assert entry["expected_evidence_files"] == ["src/real.py"]
    assert entry["files_expected"] == 1


_E2E_ANCHOR_KEY = "e2e-anchor-key-that-is-long-enough-32chars"


def test_conflicting_valid_hmacs_degrade_end_to_end(tmp_path: Path) -> None:
    """A correct SHA plus conflicting valid HMACs never launder."""
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(
        tmp_path,
        root,
        "--path",
        ".",
        "--dimensions",
        "mid_level_elegance",
        anchor_key=_E2E_ANCHOR_KEY,
    )
    packet_sha = _query(root)["blind_packet_sha256"]

    payload_path = root / "conflict.json"
    payload_path.write_text(
        json.dumps(
            {
                "issues": [],
                "dimension_coverage": {
                    "mid_level_elegance": {"files_read": ["src/real.py"]}
                },
                "reviewed_packet": {
                    "packet_sha256": packet_sha,
                    "packet_hmac": "a" * 64,
                },
                "provenance": {
                    "packet_sha256": packet_sha,
                    "packet_hmac": "b" * 64,
                },
            }
        ),
        encoding="utf-8",
    )
    result = _import(tmp_path, root, payload_path, anchor_key=_E2E_ANCHOR_KEY)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "malformed or ambiguous" in result.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == []
    assert entry["files_expected"] is None


def test_correct_hmac_joins_with_anchor_key_and_degrades_without_it(
    tmp_path: Path,
) -> None:
    """The prepared HMAC is recomputed at import over the exact retained bytes."""
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(
        tmp_path,
        root,
        "--path",
        ".",
        "--dimensions",
        "mid_level_elegance",
        anchor_key=_E2E_ANCHOR_KEY,
    )
    query = _query(root)
    packet_sha = query["blind_packet_sha256"]
    # The printed digest is computed over the immutable packet bytes; recompute
    # it here exactly as a careful harness would, from the retained snapshot.
    snapshots = sorted(
        (root / ".amussis" / "review_packets").glob("review_packet_blind_*.json")
    )
    assert len(snapshots) == 1
    packet_bytes = snapshots[0].read_bytes()
    assert hashlib.sha256(packet_bytes).hexdigest() == packet_sha
    correct_hmac = hmac_mod.new(
        _E2E_ANCHOR_KEY.encode(), packet_bytes, hashlib.sha256
    ).hexdigest()
    assert correct_hmac == query["blind_packet_hmac"]

    payload_path = root / "anchored.json"
    payload_path.write_text(
        json.dumps(
            {
                "issues": [],
                "dimension_coverage": {
                    "mid_level_elegance": {"files_read": ["src/real.py"]}
                },
                "reviewed_packet": {
                    "packet_sha256": packet_sha,
                    "packet_hmac": correct_hmac,
                },
            }
        ),
        encoding="utf-8",
    )

    joined = _import(tmp_path, root, payload_path, anchor_key=_E2E_ANCHOR_KEY)
    assert joined.returncode == 0, joined.stdout + joined.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == ["src/real.py"]
    assert entry["files_expected"] == 1

    # Same correct digest, but the operator key is absent at import: the claim
    # cannot be verified, so the join degrades honestly rather than trusting it.
    (root / ".amussis" / "state.json").unlink()
    unkeyed = _import(tmp_path, root, payload_path)
    assert unkeyed.returncode == 0, unkeyed.stdout + unkeyed.stderr
    assert "cannot be verified" in unkeyed.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["expected_evidence_files"] == []
    assert entry["files_expected"] is None


def test_coverage_display_survives_packet_and_query_deletion(tmp_path: Path) -> None:
    """The import copies evidence into state: display never re-reads artifacts.

    Once the join is persisted, the immutable packet has done its job -- a
    cleanup that removes every retained packet and the whole query artifact
    must not degrade what ``review --coverage`` already measured.
    """
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet_sha = _query(root)["blind_packet_sha256"]
    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/real.py"],
        packet_sha256=packet_sha,
    )
    result = _import(tmp_path, root, payload)
    assert result.returncode == 0, result.stdout + result.stderr

    for snapshot in (root / ".amussis" / "review_packets").glob(
        "review_packet_blind_*"
    ):
        snapshot.unlink()
    (root / ".amussis" / "query.json").unlink()

    coverage = _run_cli(tmp_path, root, "review", "--coverage", "--format", "json")
    assert coverage.returncode == 0, coverage.stdout + coverage.stderr
    document = json.loads(coverage.stdout)
    entry = document["dimensions"]["mid_level_elegance"]
    assert entry["expected"] == 1
    assert entry["read"] == 1
    assert entry["coverage_ratio"] == 1.0


def test_retargeted_symlink_after_prepare_does_not_inflate_coverage(
    tmp_path: Path,
) -> None:
    """A frozen expectation must not follow a later retarget.

    Prepare freezes ``src/real.py`` as a plain file. The file is then replaced
    by a symlink to ``src/other.py`` and the reviewer reports reading
    ``src/real.py`` -- physically true: they read ``other.py``'s content, and
    the self-report correctly canonicalizes to that. But the packet's frozen
    expectation must stay ``src/real.py``: re-resolving it at import time
    would drag it onto ``other.py`` too, and the ratio would read 1.0 for a
    file the reviewer never actually read.
    """
    root = _project(tmp_path)
    real = root / "src" / "real.py"
    other = root / "src" / "other.py"
    real.write_text("open(__file__).close()\n", encoding="utf-8")
    other.write_text("OTHER = 1\n", encoding="utf-8")
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet = _query(root)
    assert _batch(packet, "mid_level_elegance")["evidence_files"] == ["src/real.py"]

    # The retarget: real.py now names other.py's content.
    real.unlink()
    real.symlink_to(other)

    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/real.py"],
        packet_sha256=packet["blind_packet_sha256"],
    )
    result = _import(tmp_path, root, payload)

    assert result.returncode == 0, result.stdout + result.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["files_read"] == ["src/other.py"]
    assert entry["expected_evidence_files"] == ["src/real.py"]
    assert entry["files_expected"] == 1

    coverage = _run_cli(tmp_path, root, "review", "--coverage", "--format", "json")
    assert coverage.returncode == 0, coverage.stdout + coverage.stderr
    measured = json.loads(coverage.stdout)["dimensions"]["mid_level_elegance"]
    assert measured["read"] == 1
    assert measured["expected"] == 1
    assert measured["coverage_ratio"] == 0.0


def test_unchanged_plain_file_still_measures_full_coverage(tmp_path: Path) -> None:
    """The control: without a retarget the honest join is still 1.0."""
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".", "--dimensions", "mid_level_elegance")
    packet = _query(root)
    payload = _write_payload(
        root,
        name="review.json",
        files_read=["src/real.py"],
        packet_sha256=packet["blind_packet_sha256"],
    )
    result = _import(tmp_path, root, payload)

    assert result.returncode == 0, result.stdout + result.stderr
    coverage = _run_cli(tmp_path, root, "review", "--coverage", "--format", "json")
    measured = json.loads(coverage.stdout)["dimensions"]["mid_level_elegance"]
    assert measured["coverage_ratio"] == 1.0


_STRATEGIZE_REPORT = (
    '{"score_trend":"improving","debt_trend":"stable",'
    '"executive_summary":"Fixture cycle has three mechanical findings and no '
    "review findings; strategize prioritizes the eval smell first, then satd "
    "trivia, with no clusters required because there are no review issues to "
    'organize.",'
    '"observe_guidance":"Observe all open mechanical issues and confirm none '
    'are review findings.",'
    '"reflect_guidance":"Reflect on recurring themes across the three '
    'mechanical findings.",'
    '"organize_guidance":"Organize findings by file proximity without '
    'creating artificial clusters.",'
    '"sense_check_guidance":"Sense-check the queue against the actual files '
    'before execution.",'
    '"focus_dimensions":["logic_clarity"]}'
)


def test_honest_cycle_judgment_finding_reachable_behind_promoted_trivia(
    tmp_path: Path,
) -> None:
    """scan → review import → triage → next → resolve → rescan, zero --force.

    Regression for the queue inversion: before any explicit promotion,
    the unqueued ``eval()`` judgment finding leads natural order ahead
    of auto-queue trivia. Promoting satd trivia into the persisted queue
    must not make that finding invisible: it stays served behind the
    promoted item, is fixed in code, resolved with an explicit
    attestation, and verified gone by a rescan.
    """
    root = _project(tmp_path)
    (root / "src" / "app.py").write_text(
        "def run(user):\n    return eval(user)\n", encoding="utf-8"
    )
    (root / "src" / "trivia.py").write_text(
        "# TODO: tidy\ndef ok():\n    return 1\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    _prepare(tmp_path, root, "--path", ".")
    query = _query(root)
    dimensions = query["dimensions"]
    assert len(query["investigation_batches"]) <= 9
    assert {
        dim for batch in query["investigation_batches"] for dim in batch["dimensions"]
    } == set(dimensions)
    packet_sha = query["blind_packet_sha256"]
    payload = {
        "issues": [],
        "assessments": dict.fromkeys(dimensions, 100),
        "dimension_judgment": {
            dim: {
                "dimension_character": "clean",
                "score_rationale": "fixture reviewed all files",
            }
            for dim in dimensions
        },
        "dimension_notes": {
            dim: {"issues_preventing_higher_score": "residual debt"}
            for dim in dimensions
        },
        "dimension_coverage": {
            dim: {"files_read": ["src/app.py", "src/trivia.py"]}
            for dim in dimensions
        },
        "reviewed_packet": {"packet_sha256": packet_sha},
        "provenance": {
            "kind": "blind_review_batch_import",
            "blind": True,
            "runner": "claude",
            "packet_path": query["blind_packet_path"],
            "packet_sha256": packet_sha,
        },
    }
    payload_path = root / "review.json"
    payload_path.write_text(json.dumps(payload), encoding="utf-8")
    attest = (
        "I validated this review was completed without awareness of "
        "overall score and is unbiased."
    )
    imported = _import(
        tmp_path,
        root,
        payload_path,
        "--operator-attested",
        "--attest",
        attest,
        "--scan-after-import",
    )
    assert imported.returncode == 0, imported.stdout + imported.stderr

    def triage(*args: str) -> None:
        result = _run_cli(tmp_path, root, "plan", "triage", *args)
        assert result.returncode == 0, (args, result.stdout, result.stderr)

    # Zero review issues: each stage passes vacuously, but every stage is
    # still recorded and confirmed explicitly — no completion shortcuts.
    triage("--stage", "strategize", "--report", _STRATEGIZE_REPORT)
    triage("--stage", "observe", "--report", '{"assessments":[]}')
    triage(
        "--confirm",
        "observe",
        "--attestation",
        "I confirm the observe stage for logic_clarity and "
        "design_coherence dimensions was reviewed against the fixture "
        "files and no review issues remain unassessed in this cycle.",
    )
    triage(
        "--stage",
        "reflect",
        "--report",
        "Reflect stage report for the fixture cycle. There are no open "
        "review issues to account for, so the coverage ledger is "
        "vacuously complete. ## Coverage Ledger\nNo open review issues "
        "exist in this cycle; every dimension including logic_clarity "
        "was considered and none produced findings. The mechanical "
        "findings are outside review accounting.",
    )
    triage(
        "--confirm",
        "reflect",
        "--attestation",
        "I confirm the reflect stage strategy was reviewed: no clusters "
        "are needed because there are no open review issues in this "
        "fixture cycle, and mechanical findings proceed to execution "
        "directly.",
    )
    triage(
        "--stage",
        "organize",
        "--report",
        "Organize stage report for fixture cycle with no open review "
        "issues and therefore no manual clusters required; mechanical "
        "findings remain individual queue items ordered by severity.",
    )
    triage(
        "--confirm",
        "organize",
        "--attestation",
        "I confirm the organize stage: no manual clusters are required "
        "in this cycle because there are no open review issues, and "
        "each mechanical finding stands alone in the execution queue.",
    )
    triage(
        "--stage",
        "enrich",
        "--report",
        "Enrich stage report for fixture cycle: no enriched clusters "
        "exist because there are no open review issues, so there are "
        "no action steps to enrich in this cycle.",
    )
    triage(
        "--confirm",
        "enrich",
        "--attestation",
        "I confirm the enrich stage: there are no clusters or action "
        "steps to enrich because this cycle contains no open review "
        "issues, only mechanical findings handled individually.",
    )
    triage(
        "--stage",
        "sense-check",
        "--report",
        "Sense-check stage report for fixture cycle. ## Decision Ledger\n"
        "workflow::create-plan: keep\n"
        "triage::strategize: keep\n"
        "triage::observe: keep\n"
        "triage::reflect: keep\n"
        "triage::organize: keep\n"
        "triage::enrich: keep\n"
        "triage::sense-check: keep\n"
        "triage::commit: keep\n"
        "I re-read src/app.py and src/trivia.py directly and verified "
        "every live queue target above against the plan on disk for "
        "this cycle.",
    )
    triage(
        "--confirm",
        "sense-check",
        "--attestation",
        "I confirm the sense-check stage: I re-read src/app.py and "
        "src/trivia.py, verified each Decision Ledger line against the "
        "live queue, and confirmed the cycle is ready to complete "
        "triage and execute.",
    )
    triage(
        "--complete",
        "--strategy",
        "Execute mechanical findings in severity order: remove the "
        "eval() call in src/app.py first because it is a high-severity "
        "security-relevant smell, then resolve the TODO satd marker in "
        "src/trivia.py and the todo_fixme smell, verifying each fix "
        "with a rescan and confirming the strict score improves before "
        "closing the cycle.",
    )

    nxt = _run_cli(tmp_path, root, "next")
    assert nxt.returncode == 0, nxt.stdout + nxt.stderr
    assert "execute" in nxt.stdout.lower()
    assert "smells::src/app.py::eval_exec" in nxt.stdout
    assert "satd::src/trivia.py" not in nxt.stdout

    promoted = _run_cli(tmp_path, root, "plan", "promote", "satd::src/trivia.py", "bottom")
    assert promoted.returncode == 0, promoted.stdout + promoted.stderr

    queue = _run_cli(tmp_path, root, "plan", "queue")
    assert queue.returncode == 0, queue.stdout + queue.stderr
    # The regression: promoted satd trivia is queued; the judgment eval
    # finding must remain served behind it, not gated out of the queue.
    assert "eval()/exec() usage" in queue.stdout

    # Explicit reprioritization (not a force flag): the security-relevant
    # judgment finding goes to the queue head so it can resolve first.
    reordered = _run_cli(
        tmp_path, root, "plan", "reorder", "smells::src/app.py::eval_exec", "top"
    )
    assert reordered.returncode == 0, reordered.stdout + reordered.stderr

    (root / "src" / "app.py").write_text(
        "def run(user):\n    return str(user)\n", encoding="utf-8"
    )
    resolved = _run_cli(
        tmp_path,
        root,
        "plan",
        "resolve",
        "smells::src/app.py::eval_exec",
        "--note",
        "Replaced the eval(user) call with str(user) so user input is "
        "treated as data, never executed as code; verified the module "
        "imports cleanly after the change.",
        "--confirm",
    )
    assert resolved.returncode == 0, resolved.stdout + resolved.stderr

    _scan(tmp_path, root)
    state = _state(root)
    issues = state.get("work_items") or state.get("issues") or {}
    eval_issue = issues.get("smells::src/app.py::eval_exec")
    assert eval_issue is None or eval_issue.get("status") != "open"


def test_retrospective_packet_is_refused_for_attested_external(tmp_path: Path) -> None:
    """Default retrospective prepare cannot be attested external; opt out works."""
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    anchor_key = "e2e-retrospective-contract-anchor-key-32chars"

    def _payload(query: dict, name: str, score: float = 80.0) -> Path:
        payload = {
            "issues": [],
            "assessments": {"mid_level_elegance": score},
            "dimension_judgment": {
                "mid_level_elegance": {
                    "dimension_character": "mixed",
                    "score_rationale": "evidence based fixture rationale",
                }
            },
            "provenance": {
                "kind": "blind_review_batch_import",
                "blind": True,
                "runner": "external",
                "packet_path": query["blind_packet_path"],
                "packet_sha256": query["blind_packet_sha256"],
                "packet_hmac": query["blind_packet_hmac"],
            },
        }
        path = root / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    prepared = _prepare(
        tmp_path,
        root,
        "--dimensions",
        "mid_level_elegance",
        anchor_key=anchor_key,
    )
    assert "NOT valid for --attested-external" in prepared.stdout
    assert "--no-retrospective" in prepared.stdout
    query = _query(root)
    assert query["retrospective"] is True
    assert "narrative" not in query
    assert "prepared_packet_contract" not in query
    blind_path = Path(query["blind_packet_path"])
    blind_bytes = blind_path.read_bytes()
    assert hashlib.sha256(blind_bytes).hexdigest() == query["blind_packet_sha256"]
    assert (
        hmac_mod.new(anchor_key.encode(), blind_bytes, hashlib.sha256).hexdigest()
        == query["blind_packet_hmac"]
    )
    assert json.loads(blind_bytes)["retrospective"] is True

    refused = _import(
        tmp_path,
        root,
        _payload(query, "retro_refused.json"),
        "--attested-external",
        "--attest",
        "I reviewed this blind packet without seeing prior scores.",
        anchor_key=anchor_key,
    )
    assert refused.returncode == 2, refused.stdout + refused.stderr
    assert "retrospective" in refused.stderr.lower()
    assert "--no-retrospective" in refused.stderr
    state_after_refusal = _state(root)
    assert "mid_level_elegance" not in (
        state_after_refusal.get("subjective_assessments") or {}
    )

    _prepare(
        tmp_path,
        root,
        "--dimensions",
        "mid_level_elegance",
        "--no-retrospective",
        anchor_key=anchor_key,
    )
    non_retro = _query(root)
    assert non_retro["retrospective"] is False
    assert non_retro["blind_packet_sha256"] != query["blind_packet_sha256"]
    non_retro_bytes = Path(non_retro["blind_packet_path"]).read_bytes()
    assert hashlib.sha256(non_retro_bytes).hexdigest() == non_retro["blind_packet_sha256"]
    assert (
        hmac_mod.new(
            anchor_key.encode(), non_retro_bytes, hashlib.sha256
        ).hexdigest()
        == non_retro["blind_packet_hmac"]
    )
    assert json.loads(non_retro_bytes)["retrospective"] is False

    accepted = _import(
        tmp_path,
        root,
        _payload(non_retro, "non_retro_ok.json"),
        "--attested-external",
        "--attest",
        "I reviewed this blind packet without seeing prior scores.",
        anchor_key=anchor_key,
    )
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    state = _state(root)
    saved = state["subjective_assessments"]["mid_level_elegance"]
    assert saved["score"] == 80.0
    audit = state["assessment_import_audit"]
    assert audit[-1]["mode"] == "attested_external"
    assert audit[-1]["provenance_label"] == "verified_blind_packet"
