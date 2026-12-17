"""Tests for C#-specific security detection."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages._framework.base.shared_phases_review import phase_security
from amussis.languages._framework.base.types import LangSecurityResult
from amussis.languages.csharp.detectors.security import detect_csharp_security


def test_detect_csharp_security_flags_sql_interpolation(tmp_path):
    source = tmp_path / "Repo.cs"
    source.write_text(
        "\n".join(
            [
                "using System.Data.SqlClient;",
                'var cmd = new SqlCommand($"SELECT * FROM Users WHERE Id={userId}", conn);',
            ]
        )
    )

    entries, scanned = detect_csharp_security([str(source)], None)

    assert scanned == 1
    assert any(e["detail"]["kind"] == "sql_injection" for e in entries)


def test_detect_csharp_security_ignores_comment_lines(tmp_path):
    source = tmp_path / "Commented.cs"
    source.write_text(
        "\n".join(
            [
                '// var cmd = new SqlCommand($"SELECT * FROM Users WHERE Id={userId}", conn);',
                "// ServicePointManager.ServerCertificateValidationCallback += (_, __, ___, ____) => true;",
            ]
        )
    )

    entries, scanned = detect_csharp_security([str(source)], None)

    assert scanned == 1
    assert entries == []


def test_detect_csharp_security_random_outside_security_context_not_flagged(tmp_path):
    source = tmp_path / "RandomUi.cs"
    source.write_text(
        "\n".join(
            [
                "using System;",
                "var rng = new Random();",
                "var hue = rng.Next(0, 360);",
            ]
        )
    )

    entries, scanned = detect_csharp_security([str(source)], None)

    assert scanned == 1
    assert not any(e["detail"]["kind"] == "insecure_random" for e in entries)


@pytest.mark.parametrize(
    "zone",
    [Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR],
)
def test_detect_csharp_security_skips_excluded_zones(tmp_path, zone):
    source = tmp_path / "Generated.g.cs"
    source.write_text("var formatter = new BinaryFormatter();")

    zone_map = FileZoneMap(
        [str(source)],
        [],
        rel_fn=lambda p: Path(p).name,
        overrides={source.name: zone.value},
    )

    entries, scanned = detect_csharp_security([str(source)], zone_map)

    assert scanned == 0
    assert entries == []


@pytest.mark.parametrize("zone", [Zone.PRODUCTION, Zone.SCRIPT])
def test_detect_csharp_security_counts_production_and_script_zones(tmp_path, zone):
    source = tmp_path / "Scanned.cs"
    source.write_text("var formatter = new BinaryFormatter();")

    zone_map = FileZoneMap(
        [str(source)],
        [],
        rel_fn=lambda p: Path(p).name,
        overrides={source.name: zone.value},
    )

    entries, scanned = detect_csharp_security([str(source)], zone_map)

    assert scanned == 1
    assert any(
        entry["detail"]["kind"] == "unsafe_deserialization" for entry in entries
    )


def test_phase_security_potential_excludes_excluded_zone_files(tmp_path):
    production = tmp_path / "App.cs"
    production.write_text("var formatter = new BinaryFormatter();")
    files = [str(production)]
    overrides = {}
    for zone in (Zone.TEST, Zone.CONFIG, Zone.GENERATED, Zone.VENDOR):
        excluded = tmp_path / f"Excluded_{zone.value}.cs"
        excluded.write_text("var formatter = new BinaryFormatter();")
        files.append(str(excluded))
        overrides[excluded.name] = zone.value

    zone_map = FileZoneMap(
        files,
        [],
        rel_fn=lambda p: Path(p).name,
        overrides=overrides,
    )
    lang = SimpleNamespace(
        name="csharp",
        zone_map=zone_map,
        file_finder=lambda _root: files,
        review_cache=None,
        runtime_cache={},
        detector_coverage={},
        detect_lang_security_detailed=lambda selected, zones: LangSecurityResult(
            *detect_csharp_security(selected, zones)
        ),
    )

    issues, potentials = phase_security(
        tmp_path,
        lang,
        detect_security_issues=lambda _files, _zones, _name, **_kwargs: ([], 0),
    )

    assert potentials == {"security": 1}
    assert len(issues) == 1
    assert issues[0]["detail"]["kind"] == "unsafe_deserialization"


def test_detect_csharp_security_insecure_random_interpolated_string_fires(tmp_path):
    """``$"...{new Random().Next()}..."`` is executable interpolation, not prose."""
    source = tmp_path / "Nonce.cs"
    source.write_text(
        "\n".join(
            [
                "using System;",
                'var msg = $"token {new Random().Next()} issued";',
            ]
        )
    )

    entries, scanned = detect_csharp_security([str(source)], None)

    assert scanned == 1
    random_lines = [
        e["detail"]["line"]
        for e in entries
        if e["detail"]["kind"] == "insecure_random"
    ]
    assert random_lines == [2]

def test_detect_csharp_security_sql_in_commented_block_is_silent(tmp_path):
    """The same dynamic SQL inside /* */ stays silent; real code reports its true line."""
    source = tmp_path / "Mixed.cs"
    source.write_text(
        "\n".join(
            [
                "/* retired path:",
                'var cmd = new SqlCommand($"SELECT * FROM Users WHERE Id={userId}", conn);',
                "*/",
                "var live = new SqlCommand($\"SELECT * FROM Users WHERE Id={userId}\", conn);",
            ]
        )
    )

    entries, scanned = detect_csharp_security([str(source)], None)

    assert scanned == 1
    sql_lines = [
        e["detail"]["line"]
        for e in entries
        if e["detail"]["kind"] == "sql_injection"
    ]
    assert sql_lines == [4]

def test_detect_csharp_security_verbatim_sql_concat_fires(tmp_path):
    source = tmp_path / "Verbatim.cs"
    source.write_text(
        "\n".join(
            [
                'var cmd = new SqlCommand(@"SELECT * FROM Users WHERE Id=" + userId, conn);',
            ]
        )
    )

    entries, scanned = detect_csharp_security([str(source)], None)

    assert scanned == 1
    assert any(e["detail"]["kind"] == "sql_injection" for e in entries)
