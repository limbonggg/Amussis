"""End-to-end regressions for measurable review evidence packets.

These tests drive ``python -m amussis`` in throwaway projects because the
original defects lived across the scan/prepare/import artifact boundary, not
in any one helper. No test scans the repository checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]


def _cli_env(root: Path, tmp_path: Path, *, pin_root: bool = True) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
        "AMUSSIS_REVIEW_ANCHOR_KEY",
    ):
        env.pop(key, None)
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
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=cwd or root,
        env=_cli_env(root, tmp_path, pin_root=pin_root),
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
) -> subprocess.CompletedProcess[str]:
    result = _run_cli(
        tmp_path,
        root,
        "review",
        "--prepare",
        *extra,
        cwd=cwd,
        pin_root=pin_root,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def _query(root: Path) -> dict:
    return json.loads((root / ".amussis" / "query.json").read_text(encoding="utf-8"))


def _state(root: Path) -> dict:
    return json.loads(
        (root / ".amussis" / "state-python.json").read_text(encoding="utf-8")
    )


def _batch(query: dict, dimension: str) -> dict:
    return next(
        batch
        for batch in query["investigation_batches"]
        if batch.get("dimensions") == [dimension]
    )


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
) -> subprocess.CompletedProcess[str]:
    return _run_cli(
        tmp_path,
        root,
        "review",
        "--import",
        str(payload),
        *extra,
    )


def test_prepare_from_project_subdirectory_uses_project_root_evidence(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path)
    (root / "src" / "real.py").write_text(
        "open(__file__).close()\n", encoding="utf-8"
    )
    _scan(tmp_path, root)
    state_file = root / ".amussis" / "state-python.json"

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
        evidence = _batch(query, dimension)["evidence_files"]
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


def test_importing_packet_a_after_packet_b_prepared_degrades_to_unknown(
    tmp_path: Path,
) -> None:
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

    # Move the signal and supersede query.json with packet B. The reviewer whose
    # harness honestly names packet A must not be measured against packet B.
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
    assert "does not match the current prepared packet" in result.stderr
    entry = _state(root)["dimension_coverage"]["mid_level_elegance"]
    assert entry["files_read"] == ["src/a.py"]
    assert entry["expected_evidence_files"] == []
    assert entry["files_expected"] is None
