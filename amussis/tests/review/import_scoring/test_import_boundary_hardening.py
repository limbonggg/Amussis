"""Import-boundary hardening pins from the adversarial import audit.

Probes P3a/P3b/P10 (outside-project paths accepted and hashed), P4/Q4
(unbounded text fields), and the ``/dev/zero`` FIFO/oversized hashing vector.
Strict mode refuses the whole payload; ``--allow-partial`` drops
non-contained path entries and truncates overlong text, each with a warning
in ``_coverage_warnings`` -- the same contract ``dimension_coverage``
already had for ``files_read``.
"""

from __future__ import annotations

import json
import os
import signal
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import state as state_mod
from amussis.app.commands.review.importing.cmd import ReviewImportConfig, do_import
from amussis.base.runtime_state import runtime_scope
from amussis.engine.plan_state import empty_plan, save_plan
from amussis.intelligence.review.importing import cache as cache_mod
from amussis.intelligence.review.importing.contracts_validation import (
    validate_review_issue_payload,
)
from amussis.intelligence.review.importing.coverage import _contained_file_identity
from amussis.intelligence.review.importing.holistic import import_holistic_issues
from amussis.intelligence.review.importing.per_file import import_review_issues
from amussis.intelligence.review.importing.parse import (
    ImportParseOptions,
    ImportPayloadLoadError,
    load_import_issues_data,
)
from amussis.intelligence.review.selection import hash_file
from amussis.state import empty_state


def _load(
    tmp_path: Path,
    payload: dict,
    *,
    allow_partial: bool = False,
    project_root: Path | None = None,
) -> dict:
    payload_path = tmp_path / "payload.json"
    payload_path.write_text(json.dumps(payload))
    return load_import_issues_data(
        str(payload_path),
        options=ImportParseOptions(
            lang_name="python",
            allow_partial=allow_partial,
            project_root=project_root or tmp_path,
        ),
    )


def _issue(**overrides: object) -> dict:
    issue: dict = {
        "dimension": "naming_quality",
        "identifier": "probe-1",
        "summary": "Bad naming drift in module aliases",
        "confidence": "high",
        "suggestion": "Rename aliases consistently.",
        "related_files": ["src/ok.py"],
        "evidence": ["alias = importlib.import_module(name)"],
    }
    issue.update(overrides)
    return issue


def test_p3a_related_files_outside_project_refused_in_strict(tmp_path: Path):
    payload = {
        "issues": [
            _issue(
                related_files=[
                    "/etc/passwd",
                    "../../etc/passwd",
                    "crates/../../etc/passwd",
                    "src/ok.py",
                ]
            )
        ]
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)

    message = str(exc_info.value)
    assert "related_files[0]" in message
    assert "must be relative to the project root" in message
    assert "related_files[1]" in message


def test_p3a_related_files_outside_project_dropped_in_partial(tmp_path: Path):
    payload = {
        "issues": [
            _issue(
                related_files=[
                    "/etc/passwd",
                    "../../etc/passwd",
                    "crates/../../etc/passwd",
                    "src/ok.py",
                ]
            )
        ]
    }
    parsed = _load(tmp_path, payload, allow_partial=True)

    assert parsed["issues"][0]["related_files"] == ["src/ok.py"]
    warnings = parsed["_coverage_warnings"]
    assert any("related_files[0]" in warning for warning in warnings)
    assert any("related_files[1]" in warning for warning in warnings)
    assert any("related_files[2]" in warning for warning in warnings)


def test_related_files_symlink_escape_refused_and_dropped(tmp_path: Path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    outside = tmp_path / "outside.py"
    outside.write_text("secret\n")
    (project / "src" / "link.py").symlink_to(outside)
    payload = {"issues": [_issue(related_files=["src/link.py", "src/ok.py"])]}

    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload, project_root=project)
    assert "resolves outside the project root" in str(exc_info.value)

    parsed = _load(tmp_path, payload, allow_partial=True, project_root=project)
    assert parsed["issues"][0]["related_files"] == ["src/ok.py"]


def test_p3b_concern_file_outside_project_refused_and_dropped(tmp_path: Path):
    payload = {
        "issues": [
            _issue(
                concern_verdict="confirmed",
                concern_type="security",
                concern_file="/etc/passwd",
            )
        ]
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)
    assert "concern_file" in str(exc_info.value)
    assert "must be relative to the project root" in str(exc_info.value)

    parsed = _load(tmp_path, payload, allow_partial=True)
    assert "concern_file" not in parsed["issues"][0]
    assert any("concern_file" in warning for warning in parsed["_coverage_warnings"])


def test_dismissed_concern_file_outside_project_refused(tmp_path: Path):
    payload = {
        "issues": [
            {
                "concern_verdict": "dismissed",
                "concern_fingerprint": "fp-1",
                "concern_file": "/etc/passwd",
            }
        ]
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)
    assert "concern_file" in str(exc_info.value)


def test_p10_reviewed_files_outside_project_refused_and_dropped(tmp_path: Path):
    payload = {
        "issues": [_issue()],
        "reviewed_files": ["/etc/hostname", "../../etc/hostname", "src/ok.py"],
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)
    message = str(exc_info.value)
    assert "reviewed_files[0]" in message
    assert "must be relative to the project root" in message

    parsed = _load(tmp_path, payload, allow_partial=True)
    assert parsed["reviewed_files"] == ["src/ok.py"]
    warnings = parsed["_coverage_warnings"]
    assert any("reviewed_files[0]" in warning for warning in warnings)
    assert any("reviewed_files[1]" in warning for warning in warnings)


def test_p4_overlong_issue_text_refused_in_strict(tmp_path: Path):
    payload = {
        "issues": [
            _issue(
                identifier="i" * 5000,
                summary="Bad " + "s" * 120000,
                evidence=["e" * 50000],
                suggestion="g" * 60000,
            )
        ]
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)

    message = str(exc_info.value)
    assert "identifier exceeds 256 characters" in message
    assert "summary exceeds 2000 characters" in message
    assert "suggestion exceeds 4000 characters" in message
    assert "evidence[0] exceeds 4000 characters" in message


def test_p4_overlong_issue_text_truncated_in_partial(tmp_path: Path):
    payload = {
        "issues": [
            _issue(
                identifier="i" * 5000,
                summary="Bad " + "s" * 120000,
                evidence=["e" * 50000],
                suggestion="g" * 60000,
            )
        ]
    }
    parsed = _load(tmp_path, payload, allow_partial=True)
    issue = parsed["issues"][0]

    assert issue["identifier"] == "i" * 256
    assert len(issue["summary"]) == 2000
    assert issue["summary"].startswith("Bad ")
    assert issue["evidence"] == ["e" * 4000]
    assert issue["suggestion"] == "g" * 4000
    warnings = parsed["_coverage_warnings"]
    assert any(
        "identifier" in warning and "truncated" in warning for warning in warnings
    )
    assert any("summary" in warning and "truncated" in warning for warning in warnings)


def test_q4_overlong_context_updates_refused_and_truncated(tmp_path: Path):
    payload = {
        "issues": [],
        "context_updates": {
            "naming_quality": {
                "add": [
                    {
                        "header": "h" * 20000,
                        "description": "d" * 80000,
                        "positive": True,
                    }
                ]
            }
        },
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)
    message = str(exc_info.value)
    assert "context_updates" in message
    assert "header exceeds 500 characters" in message
    assert "description exceeds 4000 characters" in message

    parsed = _load(tmp_path, payload, allow_partial=True)
    add = parsed["context_updates"]["naming_quality"]["add"][0]
    assert add["header"] == "h" * 500
    assert add["description"] == "d" * 4000
    assert add["positive"] is True
    assert any(
        "context_updates" in warning and "truncated" in warning
        for warning in parsed["_coverage_warnings"]
    )


def test_q4_overlong_runner_model_refused_and_truncated(tmp_path: Path):
    payload = {
        "issues": [],
        "runner_usage": {"batch": {"model": "m" * 50000, "tokens_in": 7}},
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)
    assert "model exceeds 256 characters" in str(exc_info.value)

    parsed = _load(tmp_path, payload, allow_partial=True)
    entry = parsed["runner_usage"]["batch"]
    assert entry["model"] == "m" * 256
    assert entry["tokens_in"] == 7
    assert any(
        "model" in warning and "truncated" in warning
        for warning in parsed["_coverage_warnings"]
    )


def test_legitimate_payload_is_untouched_in_strict(tmp_path: Path):
    payload = {
        "issues": [_issue()],
        "reviewed_files": ["src/ok.py"],
        "context_updates": {
            "naming_quality": {
                "add": [
                    {"header": "Aliases drift", "description": "Two modules alias."}
                ]
            }
        },
        "runner_usage": {"batch": {"model": "claude-sonnet", "tokens_in": 3}},
    }
    parsed = _load(tmp_path, payload)

    assert parsed["issues"][0]["related_files"] == ["src/ok.py"]
    assert parsed["reviewed_files"] == ["src/ok.py"]
    assert (
        parsed["context_updates"]["naming_quality"]["add"][0]["header"]
        == "Aliases drift"
    )
    assert parsed["runner_usage"]["batch"]["model"] == "claude-sonnet"
    assert parsed["_coverage_warnings"] == []


def test_direct_validator_rejects_overlong_text(tmp_path: Path):
    _payload, errors = validate_review_issue_payload(
        _issue(identifier="i" * 5000, summary="Bad " + "s" * 5000),
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert any("identifier exceeds 256" in error for error in errors)
    assert any("summary exceeds 2000" in error for error in errors)


def test_direct_validator_rejects_non_contained_related_files(tmp_path: Path):
    _payload, errors = validate_review_issue_payload(
        _issue(related_files=["/etc/passwd"]),
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert any("related_files[0]" in error for error in errors)


def test_holistic_import_skips_outside_concern_file(set_project_root, tmp_path: Path):
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "ok.py").write_text("VALUE = 1\n")
    state = empty_state()
    payload = {
        "issues": [
            _issue(
                concern_verdict="confirmed",
                concern_type="security",
                concern_file="/etc/passwd",
            )
        ]
    }
    diff = import_holistic_issues(payload, state, "python", project_root=tmp_path)

    assert diff.get("skipped", 0) >= 1
    assert "/etc/passwd" not in json.dumps(state.get("work_items", {}))


def test_holistic_import_skips_overlong_summary(set_project_root, tmp_path: Path):
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "ok.py").write_text("VALUE = 1\n")
    state = empty_state()
    payload = {"issues": [_issue(summary="Bad " + "s" * 5000)]}
    diff = import_holistic_issues(payload, state, "python", project_root=tmp_path)

    assert diff.get("skipped", 0) >= 1
    assert state.get("work_items", {}) == {}


def test_do_import_partial_persists_only_contained_related_files(tmp_path: Path):
    state_file = tmp_path / "state.json"
    state_mod.save_state(state_mod.empty_state(), state_file)
    save_plan(empty_plan(), tmp_path / "plan.json")
    packet_file = tmp_path / "review.json"
    packet_file.write_text(
        json.dumps(
            {"issues": [_issue(related_files=["/etc/passwd", "src/ok.py"])]}
        )
    )
    error = do_import(
        str(packet_file),
        state_mod.load_state(state_file),
        SimpleNamespace(name="python"),
        state_file,
        import_config=ReviewImportConfig(allow_partial=True),
    )
    assert error is None

    persisted = state_mod.load_state(state_file)
    items = persisted.get("work_items", {})
    assert len(items) == 1
    stored = next(iter(items.values()))
    assert stored["detail"]["related_files"] == ["src/ok.py"]
    assert "/etc/passwd" not in json.dumps(items)


def test_cache_never_hashes_paths_outside_the_project(tmp_path: Path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "a.py").write_text("print(1)\n")
    outside = tmp_path / "canary.txt"
    outside.write_text("secret\n")
    calls: list[str] = []

    def fake_hash(path: str) -> str:
        calls.append(path)
        return "0123456789abcdef"

    state: dict = {}
    cache_mod.refresh_review_file_cache(
        state,
        reviewed_files=[str(outside), "../canary.txt", "src/a.py"],
        project_root=project,
        hash_file_fn=fake_hash,
        utc_now_fn=lambda: "2026-01-01T00:00:00+00:00",
    )

    files = state["review_cache"]["files"]
    assert set(files) == {"src/a.py"}
    assert files["src/a.py"]["content_hash"] == "0123456789abcdef"
    assert len(calls) == 1
    assert calls[0].replace("\\", "/").endswith("src/a.py")


def test_cache_never_hashes_symlink_escape(tmp_path: Path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    outside = tmp_path / "canary.txt"
    outside.write_text("secret\n")
    (project / "src" / "link.py").symlink_to(outside)
    calls: list[str] = []

    state: dict = {}
    cache_mod.refresh_review_file_cache(
        state,
        reviewed_files=["src/link.py"],
        project_root=project,
        hash_file_fn=lambda path: calls.append(path) or "0123456789abcdef",
        utc_now_fn=lambda: "2026-01-01T00:00:00+00:00",
    )

    assert state["review_cache"]["files"] == {}
    assert calls == []


def test_cache_still_hashes_absolute_path_inside_project(tmp_path: Path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    target_text_path = project / "src" / "a.py"
    target_text_path.write_text("print(1)\n")
    calls: list[str] = []

    state: dict = {}
    cache_mod.refresh_review_file_cache(
        state,
        reviewed_files=[str(target_text_path)],
        project_root=project,
        hash_file_fn=lambda path: calls.append(path) or "0123456789abcdef",
        utc_now_fn=lambda: "2026-01-01T00:00:00+00:00",
    )

    files = state["review_cache"]["files"]
    assert set(files) == {str(target_text_path)}
    assert files[str(target_text_path)]["content_hash"] == "0123456789abcdef"
    assert len(calls) == 1


def test_hash_file_normal_file_and_missing_contract(tmp_path: Path):
    source = tmp_path / "a.txt"
    source.write_text("hello world")
    digest = hash_file(str(source))
    assert len(digest) == 16
    assert digest == hash_file(str(source))
    assert hash_file(str(tmp_path / "missing.txt")) == ""


def test_hash_file_oversized_regular_file_returns_unavailable(tmp_path: Path):
    big = tmp_path / "big.bin"
    with big.open("wb") as handle:
        handle.truncate(10 * 1024 * 1024 + 1)
    assert hash_file(str(big)) == ""


def test_hash_file_never_opens_non_regular_files(tmp_path: Path, monkeypatch):
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo unavailable on this platform")
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)

    def fail_open(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("hash_file must not open non-regular files")

    monkeypatch.setattr(Path, "open", fail_open)
    assert hash_file(str(fifo)) == ""
    if Path("/dev/zero").exists():
        assert hash_file("/dev/zero") == ""


def _per_file_issue(**overrides: object) -> dict:
    issue: dict = {
        "file": "src/a.py",
        "dimension": "naming_quality",
        "identifier": "probe-1",
        "summary": "Bad naming drift in module aliases",
        "confidence": "high",
        "evidence": ["alias = importlib.import_module(name)"],
        "suggestion": "Rename aliases consistently.",
    }
    issue.update(overrides)
    return issue


def test_per_file_import_skips_file_outside_project(tmp_path: Path):
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "a.py").write_text("VALUE = 1\n")
    state = empty_state()
    payload = {
        "issues": [
            _per_file_issue(identifier="escape-rel", file="../../etc/passwd"),
            _per_file_issue(identifier="escape-abs", file="/etc/passwd"),
            _per_file_issue(identifier="ok-1", file="src/a.py"),
        ]
    }
    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        diff = import_review_issues(
            payload, state, "typescript", project_root=tmp_path
        )

    assert diff.get("skipped", 0) == 2
    items = state.get("work_items", {})
    assert len(items) == 1
    stored = next(iter(items.values()))
    assert stored["file"] == "src/a.py"
    assert "/etc/passwd" not in json.dumps(items)


def test_per_file_import_accepts_absolute_file_inside_project(tmp_path: Path):
    (tmp_path / "src").mkdir(parents=True)
    (tmp_path / "src" / "a.py").write_text("VALUE = 1\n")
    state = empty_state()
    payload = {
        "issues": [_per_file_issue(file=str(tmp_path / "src" / "a.py"))]
    }
    with runtime_scope() as runtime:
        runtime.project_root = tmp_path
        diff = import_review_issues(
            payload, state, "typescript", project_root=tmp_path
        )

    assert diff.get("skipped", 0) == 0
    items = state.get("work_items", {})
    assert len(items) == 1
    assert next(iter(items.values()))["file"] == "src/a.py"


def test_validator_rejects_non_contained_file_field(tmp_path: Path):
    _payload, errors = validate_review_issue_payload(
        _issue(file="/etc/passwd"),
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert any("issues[0].file" in error for error in errors)

    payload, errors = validate_review_issue_payload(
        _issue(file=str(tmp_path / "src" / "a.py")),
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert errors == []
    assert payload is not None
    assert payload["file"] == "src/a.py"


def test_parse_file_field_outside_project_refused_and_dropped(tmp_path: Path):
    payload = {"issues": [_issue(file="/etc/passwd")]}
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)
    assert "issues[0].file" in str(exc_info.value)

    parsed = _load(tmp_path, payload, allow_partial=True)
    assert "file" not in parsed["issues"][0]
    assert any("issues[0].file" in warning for warning in parsed["_coverage_warnings"])


def test_roast_side_door_fields_capped_in_validator(tmp_path: Path):
    _payload, errors = validate_review_issue_payload(
        _issue(
            reasoning="r" * 5000,
            concern_type="c" * 1000,
            concern_fingerprint="f" * 1000,
        ),
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert any("reasoning exceeds 4000" in error for error in errors)
    assert any("concern_type exceeds 256" in error for error in errors)
    assert any("concern_fingerprint exceeds 256" in error for error in errors)

    _payload, errors = validate_review_issue_payload(
        {
            "concern_verdict": "dismissed",
            "concern_fingerprint": "f" * 1000,
            "concern_type": "c" * 1000,
            "reasoning": "r" * 5000,
        },
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert any("concern_fingerprint exceeds 256" in error for error in errors)
    assert any("concern_type exceeds 256" in error for error in errors)
    assert any("reasoning exceeds 4000" in error for error in errors)


def test_roast_side_door_fields_truncated_in_partial(tmp_path: Path):
    payload = {
        "issues": [
            _issue(
                reasoning="r" * 5000,
                concern_type="c" * 1000,
                concern_fingerprint="f" * 1000,
            )
        ]
    }
    with pytest.raises(ImportPayloadLoadError):
        _load(tmp_path, payload)

    parsed = _load(tmp_path, payload, allow_partial=True)
    issue = parsed["issues"][0]
    assert issue["reasoning"] == "r" * 4000
    assert issue["concern_type"] == "c" * 256
    warnings = parsed["_coverage_warnings"]
    assert any(
        "reasoning" in warning and "truncated" in warning for warning in warnings
    )
    assert any(
        "concern_type" in warning and "truncated" in warning for warning in warnings
    )
    assert any(
        "concern_fingerprint" in warning and "truncated" in warning
        for warning in warnings
    )


def test_roast_evidence_and_related_files_list_caps(tmp_path: Path):
    issue = _issue(
        evidence=[f"evidence line {index}" for index in range(101)],
        related_files=[f"src/file{index}.py" for index in range(101)],
    )
    _payload, errors = validate_review_issue_payload(
        issue,
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert any("evidence exceeds 100 entries" in error for error in errors)
    assert any("related_files exceeds 100 entries" in error for error in errors)

    payload = {"issues": [issue]}
    with pytest.raises(ImportPayloadLoadError):
        _load(tmp_path, payload)

    parsed = _load(tmp_path, payload, allow_partial=True)
    assert len(parsed["issues"][0]["evidence"]) == 100
    assert len(parsed["issues"][0]["related_files"]) == 100
    warnings = parsed["_coverage_warnings"]
    assert any("evidence exceeds 100 entries" in warning for warning in warnings)
    assert any("related_files exceeds 100 entries" in warning for warning in warnings)


def test_roast_context_non_string_text_refused_and_dropped(tmp_path: Path):
    payload = {
        "issues": [],
        "context_updates": {
            "naming_quality": {
                "add": [
                    {
                        "header": ["h" * 10000],
                        "description": {"d": "x" * 10000},
                        "positive": True,
                    }
                ],
                "remove": [["stale" * 3000], "Aliases drift"],
            }
        },
    }
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload)
    message = str(exc_info.value)
    assert "header must be a string" in message
    assert "description must be a string" in message
    assert "remove[0] must be a string" in message

    parsed = _load(tmp_path, payload, allow_partial=True)
    updates = parsed["context_updates"]["naming_quality"]
    assert "header" not in updates["add"][0]
    assert "description" not in updates["add"][0]
    assert updates["add"][0]["positive"] is True
    assert updates["remove"] == ["Aliases drift"]
    assert "hhhh" not in json.dumps(parsed["context_updates"])
    assert any(
        "must be a string" in warning and "dropped" in warning
        for warning in parsed["_coverage_warnings"]
    )


def test_roast_symlink_to_project_root_identity_rejected(tmp_path: Path):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "ok.py").write_text("VALUE = 1\n")
    os.symlink(project, project / "rootlink", target_is_directory=True)

    assert _contained_file_identity("rootlink", project_root=project) is None
    assert (
        _contained_file_identity(str(project / "rootlink"), project_root=project)
        is None
    )

    payload = {"issues": [_issue(related_files=["rootlink", "src/ok.py"])]}
    with pytest.raises(ImportPayloadLoadError) as exc_info:
        _load(tmp_path, payload, project_root=project)
    assert "related_files[0]" in str(exc_info.value)

    parsed = _load(tmp_path, payload, allow_partial=True, project_root=project)
    assert parsed["issues"][0]["related_files"] == ["src/ok.py"]


def test_roast_hash_file_fifo_substituted_after_stat_does_not_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    if not hasattr(os, "mkfifo") or not hasattr(signal, "setitimer"):
        pytest.skip("requires POSIX fifo + setitimer")
    target = tmp_path / "a.txt"
    target.write_text("hello world")
    swapped = False

    def swap_once() -> None:
        nonlocal swapped
        if swapped:
            return
        swapped = True
        target.unlink()
        os.mkfifo(target)

    original_stat = Path.stat

    def stat_then_swap(self: Path, *args: object, **kwargs: object) -> object:
        result = original_stat(self, *args, **kwargs)  # type: ignore[arg-type]
        if str(self) == str(target):
            swap_once()
        return result

    monkeypatch.setattr(Path, "stat", stat_then_swap)

    original_open = os.open

    def open_then_swap(
        path: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if str(path) == str(target):
            swap_once()
        if dir_fd is None:
            return original_open(path, flags, mode)  # type: ignore[arg-type]
        return original_open(path, flags, mode, dir_fd=dir_fd)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", open_then_swap)

    class HashTimeout(Exception):
        pass

    def handler(signum: int, frame: object) -> None:
        raise HashTimeout("hash_file hung on a substituted FIFO")

    previous_handler = signal.signal(signal.SIGALRM, handler)
    signal.setitimer(signal.ITIMER_REAL, 5)
    try:
        result = hash_file(str(target))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous_handler)

    assert swapped
    assert stat.S_ISFIFO(os.lstat(target).st_mode)
    assert result == ""


def test_roast_evidence_lines_list_cap_and_bool_excluded(tmp_path: Path):
    issue = _issue(evidence_lines=list(range(200)) + [True, "12"])
    _payload, errors = validate_review_issue_payload(
        issue,
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert any(
        "evidence_lines exceeds 100 entries (got 200)" in error for error in errors
    )

    payload, errors = validate_review_issue_payload(
        _issue(evidence_lines=[15, True, 32]),
        label="issues[0]",
        allowed_dimensions={"naming_quality"},
        project_root=tmp_path,
    )
    assert errors == []
    assert payload is not None
    assert payload["evidence_lines"] == [15, 32]

    payload_dict = {"issues": [issue]}
    with pytest.raises(ImportPayloadLoadError):
        _load(tmp_path, payload_dict)

    parsed = _load(tmp_path, payload_dict, allow_partial=True)
    lines = parsed["issues"][0]["evidence_lines"]
    assert lines == list(range(100))
    assert all(isinstance(line, int) and not isinstance(line, bool) for line in lines)
    assert any(
        "evidence_lines exceeds 100 entries" in warning
        for warning in parsed["_coverage_warnings"]
    )
