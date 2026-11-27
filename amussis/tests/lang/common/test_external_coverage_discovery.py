"""External test discovery shares scan exclusions and reports honest units."""

from types import SimpleNamespace

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.contracts.zones import FileZoneMap
from amussis.languages._framework.base import shared_phases_review as review_mod
from amussis.languages._framework.base.shared_phases_helpers import (
    _find_external_test_files,
)
from amussis.languages._framework.base.shared_phases_review import (
    phase_test_coverage,
)
from amussis.languages.python._zones import PY_ZONE_RULES


def write(root, relative, content="pass\n"):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def language(**changes):
    return SimpleNamespace(
        external_test_dirs=["tests"],
        test_file_extensions=[".py"],
        extensions=[".py"],
        zone_rules=PY_ZONE_RULES,
        file_finder=None,
        **changes,
    )


@pytest.mark.parametrize(
    "excluded", ["tests/legacy", "tests/skipped_test.py", "tests/**/old_*.py"]
)
def test_external_tests_respect_directory_file_and_glob_exclusions(tmp_path, excluded):
    kept = write(tmp_path, "tests/kept_test.py")
    write(tmp_path, "tests/legacy/old_test.py")
    write(tmp_path, "tests/skipped_test.py")
    with runtime_scope(RuntimeContext(project_root=tmp_path, exclusions=(excluded,))):
        tests = _find_external_test_files(tmp_path / "src", language())
    assert str(kept) in tests
    if "skipped_test" in excluded:
        assert str(tmp_path / "tests/skipped_test.py") not in tests
    else:
        assert str(tmp_path / "tests/legacy/old_test.py") not in tests


@pytest.mark.parametrize("directory", ["node_modules", "__pycache__", ".venv-tests"])
def test_external_tests_prune_default_and_virtualenv_directories(tmp_path, directory):
    kept = write(tmp_path, "tests/kept_test.py")
    hidden = write(tmp_path, f"tests/{directory}/hidden_test.py")
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        assert _find_external_test_files(tmp_path / "src", language()) == {str(kept)}
    assert hidden.exists()


def test_injected_project_root_and_extensions_are_preserved(tmp_path):
    project = tmp_path / "project"
    kept = write(project, "tests/kept_test.js")
    write(project, "tests/ignored_test.py")
    lang = SimpleNamespace(
        external_test_dirs=["tests"], test_file_extensions=[".js"], extensions=[".py"]
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path / "different")):
        assert _find_external_test_files(
            project / "src", lang, get_project_root_fn=lambda: project
        ) == {str(kept)}


def test_tests_inside_scan_root_are_not_discovered_twice(tmp_path):
    write(tmp_path, "tests/kept_test.py")
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        assert _find_external_test_files(tmp_path, language()) == set()


def test_coverage_summary_labels_weighted_potential_not_file_count(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    write(
        tmp_path,
        "src/owner.py",
        "def owner():\n" + "    value = 1\n" * 98 + "    return value\n",
    )
    lang = language(
        zone_map=FileZoneMap(["src/owner.py"], PY_ZONE_RULES),
        dep_graph={"src/owner.py": {"imports": set(), "importer_count": 0}},
        name="python",
        complexity_map={},
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potential = phase_test_coverage(tmp_path / "src", lang)
    assert len(issues) == 1
    assert potential == {"test_coverage": 10}
    captured = capsys.readouterr()
    output = captured.err + captured.out
    assert "10 weighted coverage units" in output
    assert "10 production files" not in output
    assert lang.external_test_file_count == 0
    assert "external test file" not in output


def test_external_test_evidence_is_counted_and_disclosed(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write(
        tmp_path,
        "src/owner.py",
        "def owner():\n" + "    value = 1\n" * 98 + "    return value\n",
    )
    external = write(
        tmp_path,
        "tests/test_owner.py",
        "from src.owner import owner\n\ndef test_owner():\n    assert owner()\n",
    )
    root_test = write(
        tmp_path,
        "qa/test_more.py",
        "from src.owner import owner\n\ndef test_more():\n    assert owner()\n",
    )
    lang = language(
        zone_map=FileZoneMap(["src/owner.py"], PY_ZONE_RULES),
        dep_graph={"src/owner.py": {"imports": set(), "importer_count": 0}},
        name="python",
        complexity_map={},
        test_roots=["qa/**"],
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        phase_test_coverage(tmp_path / "src", lang)
    output = capsys.readouterr()
    text = output.err + output.out
    assert lang.external_test_file_count == 2
    assert "2 external test files outside the scan path considered" in text
    assert str(external) not in text
    assert str(root_test) not in text
    assert text.count("test coverage:") == 1


def test_full_scan_reports_no_external_evidence(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    write(
        tmp_path,
        "src/owner.py",
        "def owner():\n" + "    value = 1\n" * 98 + "    return value\n",
    )
    write(
        tmp_path,
        "tests/test_owner.py",
        "from src.owner import owner\n\ndef test_owner():\n    assert owner()\n",
    )
    lang = language(
        zone_map=FileZoneMap(["src/owner.py"], PY_ZONE_RULES),
        dep_graph={"src/owner.py": {"imports": set(), "importer_count": 0}},
        name="python",
        complexity_map={},
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        phase_test_coverage(tmp_path, lang)
    output = capsys.readouterr()
    text = output.err + output.out
    assert lang.external_test_file_count == 0
    assert "external test file" not in text


def test_single_external_test_file_uses_singular_disclosure(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    write(
        tmp_path,
        "src/owner.py",
        "def owner():\n" + "    value = 1\n" * 98 + "    return value\n",
    )
    write(
        tmp_path,
        "tests/test_owner.py",
        "from src.owner import owner\n\ndef test_owner():\n    assert owner()\n",
    )
    lang = language(
        zone_map=FileZoneMap(["src/owner.py"], PY_ZONE_RULES),
        dep_graph={"src/owner.py": {"imports": set(), "importer_count": 0}},
        name="python",
        complexity_map={},
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        phase_test_coverage(tmp_path / "src", lang)
    output = capsys.readouterr()
    text = output.err + output.out
    assert lang.external_test_file_count == 1
    assert "1 external test file outside the scan path considered" in text
    assert "1 external test files" not in text


def test_in_scan_supplemental_file_is_not_counted_as_external(
    tmp_path, monkeypatch, capsys
):
    scan_root = tmp_path / "src"
    scan_root.mkdir()
    external = write(tmp_path, "tests/test_owner.py")
    supplemental = write(tmp_path, "src/test_owner.py")
    lang = language(
        zone_map=FileZoneMap(["src/owner.py"], PY_ZONE_RULES),
        dep_graph={"src/owner.py": {"imports": set(), "importer_count": 0}},
        name="python",
        complexity_map={},
    )
    monkeypatch.setattr(
        review_mod,
        "_find_external_test_files",
        lambda *_args: {str(external), str(supplemental)},
    )
    monkeypatch.setattr(
        review_mod, "detect_test_coverage", lambda *_args, **_kwargs: ([], 0)
    )

    phase_test_coverage(scan_root, lang)

    output = capsys.readouterr()
    text = output.err + output.out
    assert lang.external_test_file_count == 1
    assert "1 external test file outside the scan path considered" in text


def test_failed_detection_leaves_external_count_at_zero(tmp_path, monkeypatch):
    external = write(tmp_path, "tests/test_owner.py")
    lang = language(
        zone_map=FileZoneMap(["src/owner.py"], PY_ZONE_RULES),
        dep_graph={"src/owner.py": {"imports": set(), "importer_count": 0}},
        name="python",
        complexity_map={},
    )
    monkeypatch.setattr(
        review_mod, "_find_external_test_files", lambda *_args: {str(external)}
    )

    def fail_detection(*_args, **_kwargs):
        raise RuntimeError("coverage detector failed")

    monkeypatch.setattr(review_mod, "detect_test_coverage", fail_detection)

    with pytest.raises(RuntimeError, match="coverage detector failed"):
        phase_test_coverage(tmp_path / "src", lang)

    assert lang.external_test_file_count == 0
