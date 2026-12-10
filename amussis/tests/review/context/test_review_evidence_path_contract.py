"""Prepare evidence must be project-root-relative and project-contained.

These tests pin the path contract at the prepare boundary: a discovery key is
never re-anchored at the process CWD, scan-subdirectory evidence keeps its
project-relative prefix, nested directory signals use the same full directory
key universe as ``structure.directory_profiles``, and the scope filter refuses
``..``, outside-absolute, and symlink-escape spellings.
"""

from __future__ import annotations

from pathlib import Path

from amussis.intelligence.review import build_holistic_context
from amussis.intelligence.review.prepare import (
    HolisticReviewPrepareOptions,
    prepare_holistic_review,
)
from amussis.intelligence.review.prepare_holistic_scope import (
    collect_allowed_review_files,
    file_in_allowed_scope,
    filter_evidence_to_scope,
)
from amussis.state import empty_state
from amussis.tests.review.context.test_holistic_review import _mock_lang


def _write(path: Path, content: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path.as_posix()


def test_prepare_from_project_subdirectory_does_not_prefix_discovery_keys(
    tmp_path: Path, set_project_root, monkeypatch
) -> None:
    source = tmp_path / "src" / "real.py"
    _write(source, "conn = open('db.sqlite3')\n")
    monkeypatch.chdir(source.parent)

    files = ["src/real.py"]
    lang = _mock_lang(files)
    lang.name = "python"

    packet = prepare_holistic_review(
        source.parent,
        lang,
        empty_state(),
        options=HolisticReviewPrepareOptions(
            files=files,
            dimensions=["mid_level_elegance"],
        ),
    )

    coupling = packet["holistic_context"]["coupling"]
    assert coupling["module_level_io"][0]["file"] == "src/real.py"
    batch = next(
        item
        for item in packet["investigation_batches"]
        if item["dimensions"] == ["mid_level_elegance"]
    )
    assert batch["evidence_files"] == ["src/real.py"]
    assert "src/src/" not in repr(packet)


def test_scan_subdirectory_sibling_evidence_keeps_project_prefix(
    tmp_path: Path, set_project_root
) -> None:
    pkg = tmp_path / "src" / "pkg"
    _write(pkg / "alpha.py", "import shared_one\nimport shared_two\n")
    _write(pkg / "beta.py", "import shared_one\nimport shared_two\n")
    _write(pkg / "gamma.py", "import shared_two\n")
    files = ["src/pkg/alpha.py", "src/pkg/beta.py", "src/pkg/gamma.py"]

    ctx = build_holistic_context(
        tmp_path / "src",
        _mock_lang(files),
        empty_state(),
        files=files,
    )

    sibling = ctx["conventions"]["sibling_behavior"]
    assert set(sibling) == {"src/pkg/"}
    outliers = sibling["src/pkg/"]["outliers"]
    assert [item["file"] for item in outliers] == ["src/pkg/gamma.py"]


def test_nested_error_strategy_directories_do_not_collide_and_yield_evidence(
    tmp_path: Path, set_project_root
) -> None:
    error_source = (
        "try:\n"
        "    risky()\n"
        "except ValueError:\n"
        "    raise RuntimeError('failed')\n"
        "return None\n"
    )
    files: list[str] = []
    for module in ("src", "lib"):
        for name in ("alpha", "beta", "gamma"):
            _write(tmp_path / module / "pkg" / f"{name}.py", error_source)
            files.append(f"{module}/pkg/{name}.py")

    lang = _mock_lang(files)
    lang.name = "python"
    packet = prepare_holistic_review(
        tmp_path,
        lang,
        empty_state(),
        options=HolisticReviewPrepareOptions(
            files=files,
            dimensions=["error_consistency"],
        ),
    )

    strategies = packet["holistic_context"]["errors"]["strategy_by_directory"]
    assert set(strategies) == {"src/pkg/", "lib/pkg/"}
    assert "pkg/" not in strategies

    batch = next(
        item
        for item in packet["investigation_batches"]
        if item["dimensions"] == ["error_consistency"]
    )
    evidence = set(batch["evidence_files"])
    assert "src/pkg/alpha.py" in evidence
    assert "lib/pkg/alpha.py" in evidence


def test_scope_filter_refuses_parent_absolute_and_symlink_escapes(
    tmp_path: Path, set_project_root
) -> None:
    source = tmp_path / "src" / "a.py"
    _write(source, "VALUE = 1\n")
    outside = tmp_path.parent / "outside-project.py"
    outside.write_text("VALUE = 2\n", encoding="utf-8")
    link = tmp_path / "src" / "link.py"
    link.symlink_to(outside)

    allowed = collect_allowed_review_files(
        [
            "src/a.py",
            "./src/a.py",
            "../outside-project.py",
            str(outside),
            "src/link.py",
        ],
        _mock_lang([]),
        base_path=tmp_path,
    )

    assert allowed == {"src/a.py"}
    assert file_in_allowed_scope("src/a.py", allowed) is True
    assert file_in_allowed_scope("./src/a.py", allowed) is True
    assert file_in_allowed_scope("../outside-project.py", allowed) is False
    assert file_in_allowed_scope(str(outside), allowed) is False
    assert file_in_allowed_scope("src/link.py", allowed) is False

    scoped = filter_evidence_to_scope(
        {
            "dimensions": ["mid_level_elegance"],
            "evidence_files": [
                "src/a.py",
                "../outside-project.py",
                str(outside),
                "src/link.py",
            ],
        },
        allowed,
    )
    assert scoped["evidence_files"] == ["src/a.py"]


def test_scope_filter_respects_scan_root_inside_project(
    tmp_path: Path, set_project_root
) -> None:
    _write(tmp_path / "src" / "a.py", "VALUE = 1\n")
    _write(tmp_path / "lib" / "b.py", "VALUE = 2\n")

    allowed = collect_allowed_review_files(
        ["src/a.py", "lib/b.py"],
        _mock_lang([]),
        base_path=tmp_path / "src",
    )

    assert allowed == {"src/a.py"}


def test_drive_relative_spelling_is_rejected_even_when_contained(tmp_path: Path) -> None:
    """``C:relative`` spellings stay refused on every platform.

    A drive-relative Windows path names the drive's *current directory*, not a
    fixed location, so it can never be proof of containment; on POSIX the same
    spelling would otherwise resolve inside the project as a plain filename
    and silently alias a real file. The non-absolute drive check is what keeps
    both refusal modes, and it must not depend on platform.
    """
    from amussis.intelligence.review.prepare_holistic_scope import (
        canonical_project_path,
    )

    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    assert canonical_project_path("C:relative.py", project_root=root) is None
    assert canonical_project_path("c:src/real.py", project_root=root) is None
    # A drive *injection* -- drive prefix on an otherwise POSIX-relative string --
    # is not absolute on any platform and stays refused too.
    assert canonical_project_path("C:/../../etc/passwd", project_root=root) is None


def test_absolute_in_project_input_canonicalizes_regardless_of_platform_shape(
    tmp_path: Path,
) -> None:
    """Legitimate absolute inputs are resolved, never drive-rejected.

    This is the ordering invariant the Windows regression violated: on Windows
    every absolute in-project path is drive-qualified (``C:/...``), so applying
    the drive-prefix refusal to absolute inputs dropped the entire discovery
    inventory. POSIX cannot spell a drive-qualified absolute path, but the
    contract side this test pins is platform-independent: an absolute input
    inside the project canonicalizes to its project-relative identity, and the
    drive heuristic is only ever consulted for *non-absolute* input. The
    drive-qualified Windows spelling itself is exercised by CI on that platform.
    """
    from amussis.intelligence.review.prepare_holistic_scope import (
        canonical_project_path,
    )

    root = tmp_path / "project"
    source = root / "src" / "real.py"
    source.parent.mkdir(parents=True)
    source.write_text("VALUE = 1\n", encoding="utf-8")

    assert canonical_project_path(str(source), project_root=root) == "src/real.py"


def test_absolute_outside_project_input_is_still_refused(tmp_path: Path) -> None:
    """The absolute-input acceptance is not a blanket pass: containment holds."""
    from amussis.intelligence.review.prepare_holistic_scope import (
        canonical_project_path,
    )

    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    outside = tmp_path / "elsewhere" / "evil.py"
    outside.parent.mkdir(parents=True)
    outside.write_text("VALUE = 1\n", encoding="utf-8")

    assert canonical_project_path(str(outside), project_root=root) is None
