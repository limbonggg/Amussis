"""Tests for Python Bandit adapter zone filtering behavior."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.discovery.file_paths import rel
from amussis.base.discovery.paths import get_project_root
from amussis.base.process_runner import UnsafeToolInvocationError
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.contracts.zones import COMMON_ZONE_RULES, FileZoneMap, Zone
from amussis.languages.python import _security
from amussis.languages.python.detectors import bandit_adapter as adapter_mod


@dataclass
class _StubZoneMap:
    zone: Zone

    def get(self, _path: str) -> Zone:
        return self.zone


class _RelOnlyZoneMap:
    def get(self, path: str) -> Zone:
        return Zone.TEST if path.startswith("amussis/tests/") else Zone.PRODUCTION


def _sample_result(*, test_id: str = "B108") -> dict[str, object]:
    return {
        "filename": "amussis/tests/test_file.py",
        "test_id": test_id,
        "issue_severity": "MEDIUM",
        "issue_confidence": "MEDIUM",
        "line_number": 10,
        "issue_text": "hardcoded temp path",
        "test_name": "hardcoded_tmp_directory",
        "code": "x = '/tmp/demo'",
        "more_info": "https://example.test",
    }


def test_to_security_entry_skips_test_zone():
    entry = adapter_mod._to_security_entry(_sample_result(), _StubZoneMap(Zone.TEST))
    assert entry is None


def test_to_security_entry_skips_config_zone():
    entry = adapter_mod._to_security_entry(_sample_result(), _StubZoneMap(Zone.CONFIG))
    assert entry is None


def test_to_security_entry_keeps_production_zone():
    entry = adapter_mod._to_security_entry(
        _sample_result(),
        _StubZoneMap(Zone.PRODUCTION),
    )
    assert isinstance(entry, dict)
    import hashlib

    digest = hashlib.sha256("x = '/tmp/demo'".encode()).hexdigest()[:16]
    assert entry["name"] == f"security::B108::{digest}"


def test_to_security_entry_ignores_code_block_line_numbers():
    """A finding's id is its source text, not the numbered position bandit renders."""
    first = {
        **_sample_result(),
        "line_number": 10,
        "code": "9 before = 1\n10 x = '/tmp/demo'\n11 after = 2\n",
    }
    shifted = {
        **_sample_result(),
        "line_number": 40,
        "code": "39 before = 1\n40 x = '/tmp/demo'\n41 after = 2\n",
    }
    a = adapter_mod._to_security_entry(first, _StubZoneMap(Zone.PRODUCTION))
    b = adapter_mod._to_security_entry(shifted, _StubZoneMap(Zone.PRODUCTION))
    assert a is not None and b is not None
    assert a["name"] == b["name"]


def test_to_security_entry_insertion_above_keeps_id():
    """A line inserted above a finding shifts its window, not its identity."""
    before = {
        **_sample_result(),
        "line_number": 10,
        "code": "9 y = 0\n10 x = '/tmp/demo'\n11 z = 1\n",
    }
    after = {
        **_sample_result(),
        "line_number": 11,
        "code": "10 inserted = 0\n11 x = '/tmp/demo'\n12 z = 1\n",
    }
    a = adapter_mod._to_security_entry(before, _StubZoneMap(Zone.PRODUCTION))
    b = adapter_mod._to_security_entry(after, _StubZoneMap(Zone.PRODUCTION))
    assert a is not None and b is not None
    assert a["name"] == b["name"]


def test_to_security_entry_selects_line_before_truncating():
    """A finding line past the stored 200-char budget keeps its identity."""
    import hashlib
    from amussis.languages.python.detectors.bandit_identity import identity_content

    line_text = "token = 'sk-live-1234567890'"
    base = {**_sample_result(), "line_number": 2}
    first = {**base, "code": "1 " + "a" * 220 + "\n2 " + line_text + "\n"}
    second = {**base, "code": "1 " + "b" * 220 + "\n2 " + line_text + "\n"}

    a = adapter_mod._to_security_entry(first, _StubZoneMap(Zone.PRODUCTION))
    b = adapter_mod._to_security_entry(second, _StubZoneMap(Zone.PRODUCTION))

    assert a is not None and b is not None
    assert a["name"] == b["name"]
    digest = hashlib.sha256(line_text.encode()).hexdigest()[:16]
    assert a["name"] == f"security::B108::{digest}"
    # Stored content is the normalized line, so the shared identity rule
    # reproduces it unchanged.
    assert a["detail"]["content"] == line_text
    assert identity_content(a["detail"]["content"], 2) == a["detail"]["content"]


def test_to_security_entry_plain_code_matches_numbered_single_line():
    plain = {**_sample_result(), "line_number": 10, "code": "x = '/tmp/demo'"}
    numbered = {**_sample_result(), "line_number": 10, "code": "10 x = '/tmp/demo'"}
    a = adapter_mod._to_security_entry(plain, _StubZoneMap(Zone.PRODUCTION))
    b = adapter_mod._to_security_entry(numbered, _StubZoneMap(Zone.PRODUCTION))
    assert a is not None and b is not None
    assert a["name"] == b["name"]


def test_to_security_entry_normalizes_absolute_paths_before_zone_lookup():
    result = _sample_result()
    result["filename"] = str(get_project_root() / "amussis/tests/test_file.py")
    entry = adapter_mod._to_security_entry(result, _RelOnlyZoneMap())
    assert entry is None


def test_to_security_entry_skips_test_zone_with_abs_key_zone_map():
    abs_path = str(get_project_root() / "amussis/tests/test_file.py")
    zone_map = FileZoneMap([abs_path], COMMON_ZONE_RULES, rel_fn=rel)
    result = _sample_result()
    result["filename"] = abs_path

    entry = adapter_mod._to_security_entry(result, zone_map)
    assert entry is None


def _result_for_file(
    path: Path, *, line_number: int = 1, test_id: str = "B608"
) -> dict[str, object]:
    result = _sample_result(test_id=test_id)
    result["filename"] = str(path)
    result["line_number"] = line_number
    return result


def test_to_security_entry_honors_ruff_noqa_for_matching_code(tmp_path):
    """``# noqa: S608`` suppresses the matching Bandit ``B608`` finding."""
    src = tmp_path / "q.py"
    src.write_text('q = f"SELECT * FROM {t}"  # noqa: S608\n')
    entry = adapter_mod._to_security_entry(
        _result_for_file(src), _StubZoneMap(Zone.PRODUCTION)
    )
    assert entry is None


def test_to_security_entry_honors_bare_ruff_noqa(tmp_path):
    """A bare ``# noqa`` suppresses every check on the line."""
    src = tmp_path / "q.py"
    src.write_text('q = f"SELECT * FROM {t}"  # noqa\n')
    entry = adapter_mod._to_security_entry(
        _result_for_file(src), _StubZoneMap(Zone.PRODUCTION)
    )
    assert entry is None


def test_unexpected_value_error_from_runner_propagates(tmp_path, monkeypatch):
    """Programming errors from run_bounded must not become error scan status."""
    def _boom(*_args, **_kwargs):
        raise ValueError("bad run_bounded argument")

    monkeypatch.setattr(adapter_mod, "run_bounded", _boom)

    with pytest.raises(ValueError, match="bad run_bounded argument"):
        adapter_mod.detect_with_bandit_result(tmp_path, zone_map=None)


def test_unsafe_tool_invocation_maps_to_error_status(tmp_path, monkeypatch):
    """The spawn-seam refusal remains a covered execution error for bandit."""
    def _refuse(*_args, **_kwargs):
        raise UnsafeToolInvocationError("batch shim refused")

    monkeypatch.setattr(adapter_mod, "run_bounded", _refuse)

    result = adapter_mod.detect_with_bandit_result(tmp_path, zone_map=None)

    assert result.status.state == "error"
    assert "batch shim refused" in result.status.detail


def test_to_security_entry_ignores_noqa_for_unrelated_code(tmp_path):
    """``# noqa: E501`` does not suppress an unrelated ``B608`` finding."""
    src = tmp_path / "q.py"
    src.write_text('q = f"SELECT * FROM {t}"  # noqa: E501\n')
    entry = adapter_mod._to_security_entry(
        _result_for_file(src), _StubZoneMap(Zone.PRODUCTION)
    )
    assert isinstance(entry, dict)
    assert entry["detail"]["kind"] == "B608"


def test_to_security_entry_reports_when_line_has_no_noqa(tmp_path):
    """A genuinely unsuppressed line is still reported."""
    src = tmp_path / "q.py"
    src.write_text('q = f"SELECT * FROM {t}"\n')
    entry = adapter_mod._to_security_entry(
        _result_for_file(src), _StubZoneMap(Zone.PRODUCTION)
    )
    assert entry is not None
    assert entry["file"] == rel(str(src))
    assert entry["name"].startswith("security::B608::")
    assert entry["tier"] == 3
    assert entry["confidence"] == "medium"
    assert entry["summary"] == "[B608] hardcoded temp path"
    assert entry["detail"] == {
        "kind": "B608",
        "severity": "medium",
        "line": 1,
        "col": 0,
        "content": "x = '/tmp/demo'",
        "remediation": "https://example.test",
        "test_name": "hardcoded_tmp_directory",
        "source": "bandit",
    }


def test_noqa_index_reads_each_source_once_per_run(tmp_path, monkeypatch):
    """Multiple findings on one file parse it once, not once per finding."""
    src = tmp_path / "q.py"
    src.write_text(
        "a = 1  # noqa: S608\nb = 2\nc = 3  # noqa\n",
        encoding="utf-8",
    )
    opens = 0
    original_open = Path.open

    def counting_open(self, *args, **kwargs):
        nonlocal opens
        if self == src:
            opens += 1
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting_open)
    index = adapter_mod.NoqaIndex()

    assert index.suppressed(str(src), 1, "B608") is True
    assert index.suppressed(str(src), 2, "B608") is False
    assert index.suppressed(str(src), 3, "B101") is True
    assert index.suppressed(str(src), 1, "B101") is False
    assert opens == 1


def test_noqa_index_is_scoped_to_its_run(tmp_path):
    """A fresh run re-reads the file; no state leaks across runs."""
    src = tmp_path / "q.py"
    src.write_text("a = 1  # noqa: S608\n")
    first = adapter_mod.NoqaIndex()
    assert first.suppressed(str(src), 1, "B608") is True

    src.write_text("a = 1\n")
    second = adapter_mod.NoqaIndex()
    assert second.suppressed(str(src), 1, "B608") is False
    assert first.suppressed(str(src), 1, "B608") is True


def test_detect_with_bandit_shares_one_noqa_index_across_findings(monkeypatch, tmp_path):
    """Two findings in the same file must not parse it twice in one scan."""
    src = tmp_path / "q.py"
    src.write_text("a = 1  # noqa: S608\nb = 2  # noqa: S608\n")

    def finding(line_number: int) -> dict[str, object]:
        return {
            "filename": str(src),
            "test_id": "B608",
            "issue_severity": "HIGH",
            "issue_confidence": "HIGH",
            "issue_text": "sql expression",
            "line_number": line_number,
            "test_name": "hardcoded_sql_expressions",
            "code": "a = 1",
            "more_info": "https://example.test/B608",
        }

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "results": [finding(1), finding(2)],
                "metrics": {str(src.resolve()): {}},
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    opens = 0
    original_open = Path.open

    def counting_open(self, *args, **kwargs):
        nonlocal opens
        if self == src:
            opens += 1
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting_open)

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[src])

    assert result.status.state == "ok"
    assert result.entries == []
    assert opens == 1


def test_detect_with_bandit_recursive_shares_one_noqa_index(monkeypatch, tmp_path):
    """The recursive entry path shares the run's noqa index across findings."""
    src = tmp_path / "q.py"
    src.write_text("a = 1  # noqa: S608\nb = 2  # noqa: S608\n")

    def finding(line_number: int) -> dict[str, object]:
        return {
            "filename": str(src),
            "test_id": "B608",
            "issue_severity": "HIGH",
            "issue_confidence": "HIGH",
            "issue_text": "sql expression",
            "line_number": line_number,
            "test_name": "hardcoded_sql_expressions",
            "code": "a = 1",
            "more_info": "https://example.test/B608",
        }

    class _FakeCompleted:
        stdout = json.dumps({"results": [finding(1), finding(2)], "metrics": {}})

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    opens = 0
    original_open = Path.open

    def counting_open(self, *args, **kwargs):
        nonlocal opens
        if self == src:
            opens += 1
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", counting_open)

    result = adapter_mod.detect_with_bandit_result(tmp_path, None)

    assert result.status.state == "ok"
    assert result.entries == []
    assert opens == 1


def test_detect_with_bandit_uses_absolute_scan_path(monkeypatch):
    captured: dict[str, object] = {}

    class _FakeCompleted:
        stdout = '{"results": [], "metrics": {}}'

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return _FakeCompleted()

    monkeypatch.setattr(adapter_mod, "run_bounded", _fake_run)

    result = adapter_mod.detect_with_bandit_result(
        Path("."),
        zone_map=None,
        exclude_dirs=["/tmp/demo/.venv"],
    )

    assert result.status.state == "ok"
    cmd = captured["cmd"]
    assert isinstance(cmd, list)
    assert Path(cmd[-1]).is_absolute()


def _one_target_per_batch_limit(*files: Path) -> int:
    """Byte budget that fits exactly one resolved target path per batch."""
    return len(str(files[0].resolve()).encode()) + 1


def test_detect_with_bandit_discovered_files_batches_without_duplicates(monkeypatch, tmp_path):
    files = [tmp_path / f"module_{index}.py" for index in range(3)]
    first, second = (str(path.resolve()) for path in files[:2])
    monkeypatch.setattr(
        adapter_mod,
        "_TARGET_BYTES_PER_BATCH",
        len(first.encode()) + 1 + len(second.encode()) + 1,
    )
    calls: list[list[Path]] = []
    commands: list[list[str]] = []

    class _FakeCompleted:
        def __init__(self, targets: list[Path]) -> None:
            self.stdout = json.dumps(
                {
                    "results": [
                        {
                            "filename": str(target),
                            "test_id": "B102",
                            "issue_severity": "HIGH",
                            "issue_confidence": "HIGH",
                            "issue_text": "exec used",
                            "line_number": 1,
                            "test_name": "exec_used",
                            "code": "exec(value)",
                            "more_info": "https://example.test/B102",
                        }
                        for target in targets
                    ],
                    "metrics": {str(target): {} for target in targets},
                }
            )

    def _fake_run(cmd, **_kwargs):
        targets = [Path(value) for value in cmd if value.endswith(".py")]
        calls.append(targets)
        commands.append(cmd)
        return _FakeCompleted(targets)

    monkeypatch.setattr(adapter_mod, "run_bounded", _fake_run)

    result = adapter_mod.detect_with_bandit_result(
        Path("."),
        None,
        files=[*files, files[0]],
        exclude_dirs=[str(tmp_path / ".venv")],
        skip_tests=["B101"],
    )

    assert [len(targets) for targets in calls] == [2, 1]
    assert all("--exclude" in command for command in commands)
    assert all("--skip" in command for command in commands)
    assert result.status.state == "ok"
    assert result.files_scanned == 3
    assert len(result.entries) == 3


def test_detect_with_bandit_discovered_files_dedupes_entries_by_name(monkeypatch, tmp_path):
    file = tmp_path / "module.py"
    finding = {
        "filename": str(file.resolve()),
        "test_id": "B102",
        "issue_severity": "HIGH",
        "issue_confidence": "HIGH",
        "issue_text": "exec used",
        "line_number": 1,
        "test_name": "exec_used",
        "code": "exec(value)",
        "more_info": "https://example.test/B102",
    }

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "results": [finding, finding],
                "metrics": {str(file.resolve()): {}},
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "ok"
    assert len(result.entries) == 1


def test_detect_with_bandit_keeps_same_line_findings_at_different_columns(monkeypatch, tmp_path):
    """One line can hold two findings of the same test (``exec(a); exec(b)``)."""
    file = tmp_path / "module.py"
    file.write_text("exec(a); exec(b)\n")

    def _finding(column: int) -> dict:
        return {
            "filename": str(file.resolve()),
            "test_id": "B102",
            "issue_severity": "HIGH",
            "issue_confidence": "HIGH",
            "issue_text": "exec used",
            "line_number": 1,
            "col_offset": column,
            "test_name": "exec_used",
            "code": "1 exec(a); exec(b)",
            "more_info": "https://example.test/B102",
        }

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "results": [_finding(8), _finding(17)],
                "metrics": {str(file.resolve()): {}},
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "ok"
    assert len(result.entries) == 2
    assert {entry["detail"]["col"] for entry in result.entries} == {8, 17}
    assert len({entry["name"] for entry in result.entries}) == 2


def test_detect_with_bandit_keeps_same_code_at_two_lines(monkeypatch, tmp_path):
    """Identical code at two lines in one file = two findings (dedupe keys on line)."""
    file = tmp_path / "module.py"
    file.write_text("exec(value)\n")

    def _finding(line: int) -> dict:
        return {
            "filename": str(file.resolve()),
            "test_id": "B102",
            "issue_severity": "HIGH",
            "issue_confidence": "HIGH",
            "issue_text": "exec used",
            "line_number": line,
            "test_name": "exec_used",
            "code": "exec(value)",
            "more_info": "https://example.test/B102",
        }

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "results": [_finding(1), _finding(20), _finding(1)],
                "metrics": {str(file.resolve()): {}},
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "ok"
    assert len(result.entries) == 2
    assert {e["detail"]["line"] for e in result.entries} == {1, 20}


def test_detect_with_bandit_identical_findings_get_distinct_occurrence_ids(monkeypatch, tmp_path):
    """Two identical findings in one file must both survive with distinct ids."""
    file = tmp_path / "module.py"
    file.write_text("exec(value)\nexec(value)\n")

    def _finding(line: int) -> dict:
        return {
            "filename": str(file.resolve()),
            "test_id": "B102",
            "issue_severity": "HIGH",
            "issue_confidence": "HIGH",
            "issue_text": "exec used",
            "line_number": line,
            "test_name": "exec_used",
            "code": f"{line - 1} before = 1\n{line} exec(value)\n{line + 1} after = 2\n",
            "more_info": "https://example.test/B102",
        }

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "results": [_finding(1), _finding(20)],
                "metrics": {str(file.resolve()): {}},
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "ok"
    assert len(result.entries) == 2
    names = [entry["name"] for entry in result.entries]
    assert len(set(names)) == 2
    assert sum(name.endswith("#2") for name in names) == 1
    assert {entry["detail"]["line"] for entry in result.entries} == {1, 20}


def test_detect_with_bandit_discovered_files_retains_completed_batches_on_timeout(monkeypatch, tmp_path):
    files = [tmp_path / "first.py", tmp_path / "second.py"]
    monkeypatch.setattr(adapter_mod, "_TARGET_BYTES_PER_BATCH", _one_target_per_batch_limit(*files))
    calls = 0

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "results": [
                    {
                        "filename": str(files[0]),
                        "test_id": "B102",
                        "issue_severity": "HIGH",
                        "issue_confidence": "HIGH",
                        "issue_text": "exec used",
                        "line_number": 1,
                        "test_name": "exec_used",
                        "code": "exec(value)",
                        "more_info": "https://example.test/B102",
                    }
                ],
                "metrics": {str(files[0].resolve()): {}},
            }
        )

    def _fake_run(_cmd, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise subprocess.TimeoutExpired("bandit", 120)
        return _FakeCompleted()

    monkeypatch.setattr(adapter_mod, "run_bounded", _fake_run)

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=files)

    assert result.status.state == "timeout"
    assert result.status.detail.startswith("batch 2/2: timeout=")
    assert result.status.detail.endswith("s")
    assert result.files_scanned == 1
    assert len(result.entries) == 1

    assert result.status.partial is True
    coverage = result.status.coverage()
    assert coverage is not None
    assert "skipped" not in coverage.summary, coverage.summary
    assert "partial" in coverage.summary
    assert "batch 2/2" in coverage.summary


def test_detect_with_bandit_discovered_files_skips_subprocess_for_empty_input(monkeypatch):
    def _unexpected_run(*_args, **_kwargs):
        raise AssertionError("Bandit should not run for an empty source list")

    monkeypatch.setattr(adapter_mod, "run_bounded", _unexpected_run)

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[])

    assert result.status.state == "ok"
    assert result.files_scanned == 0
    assert result.entries == []


def test_detect_with_bandit_discovered_files_marks_bandit_errors_as_reduced_coverage(monkeypatch, tmp_path):
    file = tmp_path / "missing.py"

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "errors": [{"filename": str(file), "reason": "No such file"}],
                "metrics": {},
                "results": [],
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "error"
    assert result.status.detail == "batch 1/1: bandit reported 1 file error(s)"
    assert result.status.coverage() is not None


def test_partial_bandit_run_reports_incomplete_coverage_not_skipped(
    monkeypatch, tmp_path
):
    """Per-file errors still produce entries for the files that scanned.

    Rendering "bandit failed to execute — Python-specific security checks were
    skipped this scan" beside emitted findings under-reports the run: bandit
    executed and returned a report; only some files were missed.
    """
    broken = tmp_path / "broken.py"
    good = tmp_path / "good.py"

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "errors": [{"filename": str(broken), "reason": "syntax error"}],
                "metrics": {str(good): {"loc": 3}},
                "results": [
                    {
                        "filename": str(good),
                        "test_id": "B602",
                        "issue_severity": "HIGH",
                        "issue_confidence": "HIGH",
                        "issue_text": "subprocess call with shell=True",
                        "line_number": 2,
                    }
                ],
            }
        )

    monkeypatch.setattr(
        adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted()
    )

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[broken, good])

    assert result.status.state == "error"
    assert result.status.partial is True
    assert result.entries, "the scanned file's finding must survive"
    coverage = result.status.coverage()
    assert coverage is not None
    assert "skipped" not in coverage.summary, coverage.summary
    assert "partial" in coverage.summary
    assert "file error(s)" in coverage.summary

    failed = adapter_mod.BanditRunStatus(
        state="error", detail="bandit exited with status 1"
    )
    failed_coverage = failed.coverage()
    assert failed_coverage is not None
    assert "skipped" in failed_coverage.summary


def test_detect_with_bandit_discovered_files_rejects_empty_output(monkeypatch, tmp_path):
    file = tmp_path / "module.py"

    class _FakeCompleted:
        returncode = 0
        stdout = ""

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "error"
    assert result.status.detail == "batch 1/1: bandit produced no output for 1 target(s)"
    assert result.status.coverage() is not None


def test_detect_with_bandit_discovered_files_rejects_fatal_bandit_exit(monkeypatch, tmp_path):
    file = tmp_path / "module.py"

    class _FakeCompleted:
        returncode = 2
        stdout = json.dumps(
            {
                "errors": [],
                "metrics": {str(file): {}},
                "results": [],
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "error"
    assert result.status.detail == "batch 1/1: bandit exited with status 2"
    assert result.status.coverage() is not None


def test_recursive_run_with_status_one_and_no_output_is_not_clean(monkeypatch):
    """``python -m bandit`` without the module exits 1 and prints nothing."""

    class _FakeCompleted:
        returncode = 1
        stdout = ""

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None)

    assert result.status.state == "error"
    assert result.status.detail == "bandit exited with status 1"
    assert result.status.coverage() is not None


def test_recursive_run_with_status_zero_and_no_output_stays_clean(monkeypatch):
    """bandit exits 0 with no output when the targets hold nothing to scan."""

    class _FakeCompleted:
        returncode = 0
        stdout = ""

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None)

    assert result.status.state == "ok"


def test_detect_with_bandit_discovered_files_rejects_missing_target_metrics(monkeypatch, tmp_path):
    file = tmp_path / "module.py"

    class _FakeCompleted:
        stdout = json.dumps({"errors": [], "metrics": {}, "results": []})

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=[file])

    assert result.status.state == "error"
    assert result.status.detail == "batch 1/1: bandit omitted metrics for 1 target(s)"
    assert result.status.coverage() is not None


def test_detect_with_bandit_discovered_files_keeps_the_original_total_timeout(monkeypatch, tmp_path):
    files = [tmp_path / "first.py", tmp_path / "second.py"]
    monkeypatch.setattr(adapter_mod, "_TARGET_BYTES_PER_BATCH", _one_target_per_batch_limit(*files))
    observed_timeouts: list[float] = []
    ticks = iter([100.0, 100.0, 221.0])

    def _fake_run(_targets, _zone_map, *, timeout, **_kwargs):
        observed_timeouts.append(timeout)
        return adapter_mod.BanditScanResult(
            entries=[],
            files_scanned=1,
            status=adapter_mod.BanditRunStatus(state="ok"),
        )

    monkeypatch.setattr(adapter_mod, "_run_bandit", _fake_run)
    monkeypatch.setattr(adapter_mod.time, "monotonic", lambda: next(ticks))

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=files, timeout=120)

    assert observed_timeouts == [120.0]
    assert result.files_scanned == 1
    assert result.status.state == "timeout"
    assert result.status.detail == "total timeout=120s before batch 2/2"


def test_detect_with_bandit_discovered_files_flags_silently_skipped_target(monkeypatch, tmp_path):
    """A target missing from Bandit's metrics block must not claim full coverage.

    Bandit silently skips some files without reporting an error. If the live
    path does not require every target to appear in ``metrics``, such a run
    reports ``ok``, ``coverage()`` returns ``None``, and the incomplete result
    is cached as full coverage.
    """
    files = [tmp_path / "a.py", tmp_path / "b.py"]
    monkeypatch.setattr(adapter_mod, "_TARGET_BYTES_PER_BATCH", _one_target_per_batch_limit(*files))

    class _FakeCompleted:
        stdout = json.dumps(
            {
                "results": [],
                "errors": [],
                "metrics": {str(files[0].resolve()): {"loc": 1}},
            }
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *_args, **_kwargs: _FakeCompleted())

    result = adapter_mod.detect_with_bandit_result(Path("."), None, files=files)

    assert result.status.state != "ok"
    coverage = result.status.coverage()
    assert coverage is not None
    assert coverage.status == "reduced"


def test_detect_python_security_keeps_targets_under_similarly_named_dirs(monkeypatch, tmp_path):
    """``--exclude <root>/build`` must not swallow ``<root>/build_tools/mod.py``.

    Bandit glob-ifies an exclude only when the path is an existing directory;
    otherwise it falls back to a bare ``x in path`` substring test. With no
    trailing separator, ``<root>/build`` is a substring of
    ``<root>/build_tools/mod.py``, so bandit drops that target and omits it
    from ``metrics`` — which the adapter then reports as reduced coverage.
    """
    from amussis.languages._framework.base.shared_phases_cache import (
        _security_result_is_complete,
    )

    (tmp_path / "app.py").write_text("x = 1\n")
    module = tmp_path / "build_tools" / "mod.py"
    module.parent.mkdir()
    module.write_text("import subprocess\nsubprocess.call('ls', shell=True)\n")

    def _fake_run(cmd, **_kwargs):
        exclude_value = cmd[cmd.index("--exclude") + 1] if "--exclude" in cmd else ""
        excludes = [entry for entry in exclude_value.split(",") if entry]
        targets = [value for value in cmd if value.endswith(".py")]
        scanned = [
            target for target in targets if not any(entry in target for entry in excludes)
        ]
        results = [
            {
                "filename": target,
                "test_id": "B602",
                "test_name": "subprocess_popen_with_shell_equals_true",
                "issue_severity": "HIGH",
                "issue_confidence": "HIGH",
                "issue_text": "subprocess call with shell=True",
                "line_number": 2,
                "code": "subprocess.call('ls', shell=True)",
                "more_info": "https://example.test/B602",
            }
            for target in scanned
        ]
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "results": results,
                    "errors": [],
                    "metrics": {target: {} for target in scanned},
                }
            ),
            stderr="",
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", _fake_run)
    monkeypatch.setattr(_security, "load_config", lambda: {"exclude": []})
    monkeypatch.setattr(_security, "_load_bandit_skip_tests", lambda: None)

    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        result = _security.detect_python_security(["app.py", "build_tools/mod.py"], None)

    assert "build_tools/mod.py" in {entry["file"] for entry in result.entries}
    assert _security_result_is_complete(result)
    assert result.coverage is None or result.coverage.status == "full"
    assert result.files_scanned == 2


def test_exclude_argument_adds_separator_only_where_substring_match_needs_it(tmp_path):
    """Directories need a separator; files, globs and empty entries do not."""
    existing_dir = tmp_path / "build"
    existing_dir.mkdir()
    existing_file = tmp_path / "src" / "gen.py"
    existing_file.parent.mkdir()
    existing_file.write_text("x = 1\n")

    rendered = adapter_mod._exclude_argument(
        [str(tmp_path / "dist"), str(existing_dir), str(existing_file), ".venv*", ""]
    )

    assert rendered == [
        f"{tmp_path / 'dist'}{os.sep}",
        f"{existing_dir}{os.sep}",
        str(existing_file),
        ".venv*",
        "",
    ]


_BANDIT_INSTALLED = importlib.util.find_spec("bandit") is not None
needs_bandit = pytest.mark.skipif(not _BANDIT_INSTALLED, reason="bandit not installed")


def _insecure_hash_project(tmp_path: Path) -> Path:
    """A tree whose only bandit finding is B324 (an insecure hash)."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text(
        "import hashlib\n\ndigest = hashlib.md5(b'x').hexdigest()\nprint(digest)\n"
    )
    return project


def _under(project: Path):
    return runtime_scope(RuntimeContext(project_root=project))


@needs_bandit
def test_repo_dot_bandit_skips_cannot_silence_a_finding(tmp_path: Path):
    project = _insecure_hash_project(tmp_path)
    (project / ".bandit").write_text("[bandit]\nskips = B324\n")

    with _under(project):
        recursive = adapter_mod.detect_with_bandit_result(project, None, timeout=120)
        discovered = adapter_mod.detect_with_bandit_result(
            project, None, timeout=120, files=["app.py"]
        )

    assert recursive.status.state == "ok"
    assert {entry["detail"]["kind"] for entry in recursive.entries} == {"B324"}
    assert {entry["detail"]["kind"] for entry in discovered.entries} == {"B324"}


@needs_bandit
def test_two_repo_dot_bandit_files_do_not_break_the_scan(tmp_path: Path):
    """Two ``.bandit`` files make bandit exit 2 before scanning anything."""
    project = _insecure_hash_project(tmp_path)
    (project / ".bandit").write_text("[bandit]\nskips = B324\n")
    (project / "sub").mkdir()
    (project / "sub" / ".bandit").write_text("[bandit]\ntests = B101\n")

    with _under(project):
        result = adapter_mod.detect_with_bandit_result(project, None, timeout=120)

    assert result.status.state == "ok"
    assert {entry["detail"]["kind"] for entry in result.entries} == {"B324"}


def test_invocation_uses_an_owned_ini(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    project = tmp_path / "project"
    project.mkdir()
    captured: dict[str, object] = {}

    def _fake_run(cmd, **_kwargs):
        ini_path = Path(cmd[cmd.index("--ini") + 1])
        captured["cmd"] = list(cmd)
        captured["ini_path"] = ini_path
        captured["ini_content"] = ini_path.read_text() if ini_path.exists() else None
        return SimpleNamespace(
            returncode=0, stdout=json.dumps({"results": [], "metrics": {}}), stderr=""
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", _fake_run)

    with _under(project):
        result = adapter_mod.detect_with_bandit_result(project, None)

    assert result.status.state == "ok"
    assert captured["ini_content"] == "[bandit]\n"
    ini_path = captured["ini_path"]
    assert not ini_path.exists(), "the owned ini must not outlive the run"
    assert project not in ini_path.parents, "the owned ini must not live in the tree"


def test_ini_creation_failure_is_a_detector_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Fail closed: no ini means no trusted run, not an unscoped one."""
    calls: list[object] = []

    def _cannot_create():
        raise PermissionError("read-only temp directory")

    monkeypatch.setattr(adapter_mod, "_owned_bandit_ini", _cannot_create)
    monkeypatch.setattr(adapter_mod, "run_bounded", lambda *args, **kwargs: calls.append(args))

    with _under(tmp_path):
        result = adapter_mod.detect_with_bandit_result(tmp_path, None)

    assert calls == []
    assert result.status.state == "error"
    assert "bandit ini" in result.status.detail
    assert result.status.coverage() is not None


def test_truncated_bandit_output_is_incomplete_not_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A capture cut at the runner cap may carry valid-looking JSON prefix;
    it is incomplete measurement, and the owned ini is still cleaned up."""
    from amussis.base.process_runner import BoundedCompletedProcess

    project = tmp_path / "project"
    project.mkdir()
    captured: dict[str, object] = {}

    def _fake_run(cmd, **_kwargs):
        captured["ini_path"] = Path(cmd[cmd.index("--ini") + 1])
        return BoundedCompletedProcess(
            cmd,
            0,
            json.dumps({"results": [], "metrics": {}, "errors": []}),
            "",
            output_truncated=True,
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", _fake_run)

    with _under(project):
        result = adapter_mod.detect_with_bandit_result(project, None)

    assert result.entries == []
    assert result.status.state == "parse_error"
    assert "truncated" in result.status.detail
    coverage = result.status.coverage()
    assert coverage is not None
    assert coverage.status == "reduced"
    assert coverage.reason == "parse_error"
    assert "truncated" in coverage.summary
    ini_path = captured["ini_path"]
    assert not ini_path.exists(), "the owned ini must not outlive a truncated run"


def test_refusal_cleans_up_the_owned_ini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.py").write_text("x = 1\n")
    captured: dict[str, object] = {}
    real_owned_ini = adapter_mod._owned_bandit_ini

    def _owned_ini_spy():
        path = real_owned_ini()
        captured["ini_path"] = path
        return path

    monkeypatch.setattr(adapter_mod, "_owned_bandit_ini", _owned_ini_spy)
    monkeypatch.setattr(
        adapter_mod,
        "run_bounded",
        lambda *a, **k: pytest.fail("bandit must not run when refused"),
    )

    with runtime_scope(
        RuntimeContext(project_root=project, untrusted_project=True)
    ):
        result = adapter_mod._run_bandit([project / "a.py"], None)

    assert result.status.state == "refused"
    ini_path = captured["ini_path"]
    assert not ini_path.exists(), "the owned ini must not outlive a refusal"


def test_bandit_cap_is_raised_and_truncation_is_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A raised cap still flags overflow as reduced coverage, never clean."""
    from amussis.base.process_runner import BoundedCompletedProcess

    assert adapter_mod.LARGE_MAX_OUTPUT_BYTES == 16 * 1024 * 1024
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.py").write_text("x = 1\n")
    payload = json.dumps({"results": [], "metrics": {}, "errors": []})
    captured: dict[str, object] = {}

    def _capped_run(cmd, **kwargs):
        captured["cap"] = kwargs["max_output_bytes"]
        cap = kwargs["max_output_bytes"]
        return BoundedCompletedProcess(
            cmd, 0, payload[:cap], "", output_truncated=len(payload) > cap
        )

    monkeypatch.setattr(adapter_mod, "run_bounded", _capped_run)

    monkeypatch.setattr(adapter_mod, "LARGE_MAX_OUTPUT_BYTES", 1024)
    with _under(project):
        within = adapter_mod._run_bandit([project / "a.py"], None)
    assert captured["cap"] == 1024
    assert within.status.state == "ok"
    assert within.entries == []

    monkeypatch.setattr(adapter_mod, "LARGE_MAX_OUTPUT_BYTES", 8)
    with _under(project):
        over = adapter_mod._run_bandit([project / "a.py"], None)
    assert captured["cap"] == 8
    assert over.status.state == "parse_error"
    assert "truncated" in over.status.detail
    coverage = over.status.coverage()
    assert coverage is not None
    assert coverage.status == "reduced"


def test_discovered_timeout_before_first_batch_never_creates_owned_ini(
    monkeypatch, tmp_path
):
    target = tmp_path / "a.py"
    target.write_text("x = 1\n", encoding="utf-8")
    ticks = iter([100.0, 500.0])
    monkeypatch.setattr(adapter_mod.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(
        adapter_mod,
        "_owned_bandit_ini",
        lambda: pytest.fail("expired deadline must not create an owned ini"),
    )

    with _under(tmp_path):
        result = adapter_mod.detect_with_bandit_result(
            tmp_path, None, timeout=120, files=[str(target)]
        )

    assert result.status.state == "timeout"
    assert result.status.detail == "total timeout=120s before batch 1/1"


def test_discovered_ini_failure_in_later_batch_keeps_completed_batches(
    monkeypatch, tmp_path
):
    files = [tmp_path / "first.py", tmp_path / "second.py"]
    for path in files:
        path.write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(
        adapter_mod, "_TARGET_BYTES_PER_BATCH", _one_target_per_batch_limit(*files)
    )
    real_owned_ini = adapter_mod._owned_bandit_ini
    ini_calls = 0

    def _owned_ini_spy():
        nonlocal ini_calls
        ini_calls += 1
        if ini_calls == 2:
            raise PermissionError("no temp files left")
        return real_owned_ini()

    class _FakeCompleted:
        def __init__(self, targets: list[Path]) -> None:
            self.stdout = json.dumps(
                {
                    "results": [
                        {
                            "filename": str(target),
                            "test_id": "B102",
                            "issue_severity": "HIGH",
                            "issue_confidence": "HIGH",
                            "issue_text": "exec used",
                            "line_number": 1,
                            "test_name": "exec_used",
                            "code": "exec(value)",
                            "more_info": "https://example.test/B102",
                        }
                        for target in targets
                    ],
                    "metrics": {str(target): {} for target in targets},
                }
            )

    def _fake_run(cmd, **_kwargs):
        targets = [Path(value) for value in cmd if value.endswith(".py")]
        return _FakeCompleted(targets)

    monkeypatch.setattr(adapter_mod, "_owned_bandit_ini", _owned_ini_spy)
    monkeypatch.setattr(adapter_mod, "run_bounded", _fake_run)

    with _under(tmp_path):
        result = adapter_mod.detect_with_bandit_result(
            tmp_path, None, files=[str(path) for path in files]
        )

    assert ini_calls == 2
    assert result.status.state == "error"
    assert result.status.detail.startswith(
        "batch 2/2: amussis could not create its bandit ini:"
    )
    assert result.files_scanned == 1
    assert len(result.entries) == 1
    assert result.status.partial is True
