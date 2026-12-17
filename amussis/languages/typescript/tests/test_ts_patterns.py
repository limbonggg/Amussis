"""Tests for amussis.languages.typescript.detectors.patterns — pattern anomaly detection."""

from pathlib import Path

import pytest

from amussis.languages.typescript.detectors.patterns.analysis import (
    _build_census,
    detect_pattern_anomalies_result,
)
from amussis.languages.typescript.detectors.patterns.catalog import PATTERN_FAMILIES


@pytest.fixture(autouse=True)
def _root(set_project_root):
    """Point PROJECT_ROOT at the tmp directory via RuntimeContext."""


def _write(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return p


def _detect(path: Path) -> tuple[list[dict], int]:
    result = detect_pattern_anomalies_result(path)
    return result.entries, result.population_size


class TestBuildCensus:
    def test_detects_pattern_usage(self, tmp_path):
        """Census picks up pattern families from file content."""

        _write(
            tmp_path,
            "src/tools/editor/main.ts",
            ("const settings = useAutoSaveSettings<Config>();\n"),
        )
        census, evidence = _build_census(tmp_path)
        assert len(census) > 0
        assert isinstance(evidence, dict)
        found = False
        for _area, families in census.items():
            if (
                "tool_settings" in families
                and "useAutoSaveSettings" in families["tool_settings"]
            ):
                found = True
        assert found

    def test_empty_directory(self, tmp_path):
        """Empty directory returns empty census."""

        census, evidence = _build_census(tmp_path)
        assert census == {}
        assert evidence == {}

    def test_clean_area_is_recorded_in_census(self, tmp_path):
        """A readable source area without matches is still measured."""

        _write(tmp_path, "src/tools/editor/main.ts", "const x = 1;\n")
        census, evidence = _build_census(tmp_path)
        assert "src/tools" in census
        assert census["src/tools"] == {}
        assert evidence == {}

    def test_complementary_patterns_tracked(self, tmp_path):
        """Complementary pattern families are included in census."""

        _write(
            tmp_path,
            "src/tools/viewer/main.ts",
            (
                "const result = useQuery({ queryKey: ['data'] });\n"
                "const mutation = useMutation({ mutationFn: save });\n"
            ),
        )
        census, evidence = _build_census(tmp_path)
        found_data_fetching = False
        for _area, families in census.items():
            if "data_fetching" in families:
                found_data_fetching = True
                assert "useQuery" in families["data_fetching"]
                assert "useMutation" in families["data_fetching"]
                assert "useQuery" in evidence.get(_area, {}).get("data_fetching", {})
        assert found_data_fetching


class TestDetectPatternAnomalies:
    def test_returns_empty_for_too_few_areas(self, tmp_path):
        """With <5 areas, no anomalies should be reported."""

        _write(
            tmp_path,
            "src/tools/editor/main.ts",
            (
                "const s = useAutoSaveSettings<Config>();\n"
                "const p = usePersistentToolState<Config>();\n"
            ),
        )
        anomalies, total_areas = _detect(tmp_path)
        assert anomalies == []
        assert total_areas == 1

    def test_fragmentation_detected_with_enough_areas(self, tmp_path):
        """Fragmentation is flagged when an area uses >= threshold competing patterns."""

        _write(
            tmp_path,
            "editor/sub/main.ts",
            (
                "const s = useAutoSaveSettings<Config>();\n"
                "const p = usePersistentToolState<Config>();\n"
            ),
        )
        for i in range(2, 7):
            _write(
                tmp_path,
                f"area{i}/sub/main.ts",
                (f"const s{i} = useAutoSaveSettings<Config>();\n"),
            )

        anomalies, total_areas = _detect(tmp_path)
        assert total_areas >= 5
        frag = [a for a in anomalies if "editor" in a["area"]]
        assert len(frag) >= 1
        assert frag[0]["pattern_count"] >= 2
        assert "pattern_evidence" in frag[0]
        assert "useAutoSaveSettings" in frag[0]["pattern_evidence"]

    def test_empty_directory(self, tmp_path):
        """Empty directory returns no anomalies."""

        anomalies, total_areas = _detect(tmp_path)
        assert anomalies == []
        assert total_areas == 0

    def test_clean_areas_are_measured_and_findings_do_not_change_population(
        self, tmp_path
    ):
        """Every readable area counts, and adding patterns keeps it stable."""

        for i in range(6):
            _write(tmp_path, f"area{i}/sub/main.ts", f"const x{i} = {i};\n")

        clean_anomalies, clean_total = _detect(tmp_path)
        assert clean_anomalies == []
        assert clean_total == 6

        _write(
            tmp_path,
            "area0/sub/main.ts",
            (
                "const s = useAutoSaveSettings<Config>();\n"
                "const p = usePersistentToolState<Config>();\n"
            ),
        )
        anomalies, findings_total = _detect(tmp_path)
        assert findings_total == clean_total == 6
        assert any("area0" in anomaly["area"] for anomaly in anomalies)

    def test_adoption_ratio_uses_all_scanned_areas(self, tmp_path):
        """Clean areas count in the adoption denominator, not just matched ones."""

        _write(
            tmp_path,
            "area0/sub/main.ts",
            "const s = useAutoSaveSettings<Config>();\n",
        )
        for i in range(1, 11):
            _write(tmp_path, f"area{i}/sub/main.ts", f"const x{i} = {i};\n")

        anomalies, total_areas = _detect(tmp_path)
        assert total_areas == 11
        rare = [
            anomaly
            for anomaly in anomalies
            if anomaly["family"] == "tool_settings"
            and "1/11 areas" in anomaly["review"]
        ]
        assert len(rare) == 1
        assert rare[0]["confidence"] == "low"

    def test_complementary_patterns_not_flagged(self, tmp_path):
        """Complementary patterns should never produce anomalies."""

        for i in range(6):
            _write(
                tmp_path,
                f"src/tools/tool{i}/main.ts",
                (
                    "const result = useQuery({ queryKey: ['data'] });\n"
                    "const mutation = useMutation({ mutationFn: save });\n"
                    "supabase.from('table').select('*');\n"
                ),
            )

        anomalies, total_areas = _detect(tmp_path)
        data_anomalies = [a for a in anomalies if a["family"] == "data_fetching"]
        assert len(data_anomalies) == 0

    def test_results_sorted_by_pattern_count(self, tmp_path):
        """Anomalies should be sorted by pattern_count descending."""

        _write(
            tmp_path,
            "src/tools/editor/main.ts",
            (
                "const s = useAutoSaveSettings<Config>();\n"
                "const p = usePersistentToolState<Config>();\n"
                "const t = useToolSettings();\n"
            ),
        )
        _write(
            tmp_path,
            "src/tools/viewer/main.ts",
            (
                "const s = useAutoSaveSettings<Config>();\n"
                "const p = usePersistentToolState<Config>();\n"
            ),
        )
        for i in range(3, 7):
            _write(tmp_path, f"src/tools/tool{i}/main.ts", f"const x = {i};\n")

        anomalies, _ = _detect(tmp_path)
        if len(anomalies) >= 2:
            for i in range(len(anomalies) - 1):
                assert (
                    anomalies[i]["pattern_count"] >= anomalies[i + 1]["pattern_count"]
                )


class TestPatternFamilies:
    def test_all_families_have_type(self):
        """Every family must declare a type (competing or complementary)."""
        for name, family in PATTERN_FAMILIES.items():
            assert "type" in family, f"{name} missing type"
            assert family["type"] in ("competing", "complementary"), (
                f"{name} has invalid type"
            )

    def test_competing_families_have_threshold(self):
        """Competing families must have a fragmentation_threshold."""
        for name, family in PATTERN_FAMILIES.items():
            if family["type"] == "competing":
                assert "fragmentation_threshold" in family, f"{name} missing threshold"

    def test_all_families_have_patterns(self):
        """Every family must have at least one pattern."""
        for name, family in PATTERN_FAMILIES.items():
            assert "patterns" in family, f"{name} missing patterns"
            assert len(family["patterns"]) >= 1, f"{name} has no patterns"
