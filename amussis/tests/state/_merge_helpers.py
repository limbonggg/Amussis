"""Shared fixtures for state merge contract tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.engine.contracts.zones import FileZoneMap
from amussis.state import MergeScanOptions, merge_scan
from amussis.tests.state.test_state import _make_raw_issue


def add_issue(
    state: dict,
    issue_id: str,
    detector: str,
    *,
    file: str = "src/a.py",
    lang: str = "python",
    status: str = "open",
    **extra: Any,
) -> dict:
    issue = _make_raw_issue(
        issue_id,
        detector=detector,
        file=file,
        lang=lang,
        status=status,
    )
    if extra:
        issue.update(extra)
    state["work_items"][issue["id"]] = issue
    return issue


def config_zone_map(filename: str) -> FileZoneMap:
    return FileZoneMap([filename], [], overrides={filename: "config"})


def live_config_zone_map(tmp_path: Path, filename: str = "live.py") -> FileZoneMap:
    (tmp_path / filename).write_text("x = 1\n", encoding="utf-8")
    return config_zone_map(filename)


def merge_python(
    state: dict,
    *,
    potentials: dict[str, int],
    project_root: str | Path | None = None,
    **options: Any,
) -> dict:
    return merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            potentials=potentials,
            project_root=str(project_root) if project_root is not None else None,
            **options,
        ),
    )
