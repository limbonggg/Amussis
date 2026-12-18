"""Unit and end-to-end tests for LCOV and Cobertura XML coverage ingestion."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from amussis.tests._hermetic_state import child_sandbox_env
from amussis.engine.detectors.coverage_reports import (
    CoverageReportError,
    FileCoverageMetrics,
    MAX_COBERTURA_SOURCES,
    MAX_COVERAGE_REPORT_BYTES,
    load_coverage_report,
    parse_cobertura_xml,
    parse_lcov,
)

_SAMPLE_APP_PY = """\
def compute_total(values: list[int], tax_rate: float) -> float:
    subtotal = 0
    for value in values:
        if value < 0:
            raise ValueError("negative item")
        subtotal += value
    if tax_rate < 0:
        raise ValueError("negative tax")
    discount = 0.1 if subtotal > 100 else 0.0
    net = subtotal * (1.0 - discount)
    total = net * (1.0 + tax_rate)
    return round(total, 2)


def format_receipt(customer: str, values: list[int], tax_rate: float) -> str:
    total = compute_total(values, tax_rate)
    lines = [
        f"Customer: {customer}",
        f"Items: {len(values)}",
        f"Total: {total:.2f}",
    ]
    return "\\n".join(lines)
"""


class TestLcovParsing(unittest.TestCase):
    def test_parses_sf_lf_lh_da_and_normalizes_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lcov_text = "\n".join(
                [
                    "TN:unit",
                    f"SF:{root / 'src' / 'app.py'}",
                    "DA:1,3",
                    "DA:2,1",
                    "DA:3,0",
                    "LF:3",
                    "LH:2",
                    "end_of_record",
                    "SF:src/uncovered.py",
                    "DA:1,0",
                    "DA:2,0",
                    "LF:2",
                    "LH:0",
                    "end_of_record",
                    "SF:../outside.py",
                    "LF:5",
                    "LH:5",
                    "end_of_record",
                    "SF:/etc/passwd",
                    "LF:1",
                    "LH:1",
                    "end_of_record",
                ]
            )
            metrics = parse_lcov(lcov_text, root)

            self.assertEqual(set(metrics.keys()), {"src/app.py", "src/uncovered.py"})
            app = metrics["src/app.py"]
            self.assertEqual(app.lines_found, 3)
            self.assertEqual(app.lines_hit, 2)
            self.assertAlmostEqual(app.line_rate, 2 / 3)
            self.assertTrue(app.is_covered)

            uncovered = metrics["src/uncovered.py"]
            self.assertEqual(uncovered, FileCoverageMetrics(2, 0, 0.0))
            self.assertFalse(uncovered.is_covered)

    def test_parses_da_only_and_merges_duplicate_records(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            lcov_text = "\n".join(
                [
                    "SF:src/app.py",
                    "DA:1,0",
                    "DA:2,0",
                    "end_of_record",
                    "SF:src/app.py",
                    "DA:1,4",
                    "DA:2,0",
                    "end_of_record",
                ]
            )
            metrics = parse_lcov(lcov_text, root)
            self.assertEqual(metrics["src/app.py"].lines_found, 2)
            self.assertEqual(metrics["src/app.py"].lines_hit, 1)
            self.assertTrue(metrics["src/app.py"].is_covered)

    def test_rejects_unrecognized_non_lcov_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(CoverageReportError):
                parse_lcov("this is not a coverage report\njust random text\n", Path(tmp))


class TestCoberturaXmlParsing(unittest.TestCase):
    def test_parses_classes_lines_and_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text(_SAMPLE_APP_PY, encoding="utf-8")

            xml_text = f"""<?xml version="1.0" ?>
<coverage version="7.4" line-rate="0.5">
  <sources>
    <source>{root / "src"}</source>
  </sources>
  <packages>
    <package name="src">
      <classes>
        <class name="app.py" filename="app.py" line-rate="0.5">
          <lines>
            <line number="1" hits="2"/>
            <line number="2" hits="0"/>
          </lines>
        </class>
        <class name="summary_only.py" filename="src/summary_only.py" line-rate="0.75"/>
        <class name="zero.py" filename="src/zero.py" line-rate="0.0">
          <lines>
            <line number="1" hits="0"/>
          </lines>
        </class>
        <class name="escaped.py" filename="../../etc/passwd" line-rate="1.0"/>
      </classes>
    </package>
  </packages>
</coverage>
"""
            metrics = parse_cobertura_xml(xml_text, root)

            self.assertEqual(
                set(metrics.keys()),
                {"src/app.py", "src/summary_only.py", "src/zero.py"},
            )
            self.assertEqual(metrics["src/app.py"], FileCoverageMetrics(2, 1, 0.5))
            self.assertTrue(metrics["src/app.py"].is_covered)
            self.assertTrue(metrics["src/summary_only.py"].is_covered)
            self.assertAlmostEqual(metrics["src/summary_only.py"].line_rate, 0.75)
            self.assertFalse(metrics["src/zero.py"].is_covered)

    def test_rejects_xxe_doctype_and_entity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            doctype_xml = """<?xml version="1.0"?>
<!DOCTYPE coverage [
  <!ENTITY xxe SYSTEM "file:///etc/passwd">
]>
<coverage><packages/></coverage>
"""
            with self.assertRaises(CoverageReportError) as ctx:
                parse_cobertura_xml(doctype_xml, root)
            self.assertIn("DOCTYPE", str(ctx.exception))

            entity_xml = '<?xml version="1.0"?><!ENTITY foo "bar"><coverage/>'
            with self.assertRaises(CoverageReportError):
                parse_cobertura_xml(entity_xml, root)

    def test_accepts_standard_cobertura_system_doctype(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            xml_text = (
                '<?xml version="1.0"?>'
                '<!DOCTYPE coverage SYSTEM "http://cobertura.sourceforge.net/xml/coverage-04.dtd">'
                "<coverage><packages><package name=\"src\"><classes>"
                '<class name="app.py" filename="app.py" line-rate="1.0">'
                '<lines><line number="1" hits="2"/></lines>'
                "</class></classes></package></packages></coverage>"
            )
            metrics = parse_cobertura_xml(xml_text, root)
            self.assertIn("app.py", metrics)
            self.assertTrue(metrics["app.py"].is_covered)

    def test_nested_class_lines_do_not_leak_into_parent_class(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            xml_text = (
                "<coverage><packages><package name=\"src\"><classes>"
                '<class name="outer.py" filename="src/outer.py" line-rate="0.5">'
                '<lines><line number="10" hits="1"/></lines>'
                '<class name="inner.py" filename="src/inner.py" line-rate="0.0">'
                '<lines><line number="20" hits="0"/><line number="21" hits="0"/></lines>'
                "</class></class></classes></package></packages></coverage>"
            )
            metrics = parse_cobertura_xml(xml_text, root)
            self.assertEqual(metrics["src/outer.py"].lines_found, 1)
            self.assertEqual(metrics["src/outer.py"].lines_hit, 1)
            self.assertEqual(metrics["src/inner.py"].lines_found, 2)
            self.assertEqual(metrics["src/inner.py"].lines_hit, 0)

    def test_cobertura_sources_are_capped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for index in range(1, MAX_COBERTURA_SOURCES + 1):
                (root / f"src{index}").mkdir()
            (root / f"src{MAX_COBERTURA_SOURCES}" / "app.py").write_text(
                "print('covered')\n", encoding="utf-8"
            )
            (root / f"src{MAX_COBERTURA_SOURCES + 1}").mkdir()
            (root / f"src{MAX_COBERTURA_SOURCES + 1}" / "app.py").write_text(
                "print('capped')\n", encoding="utf-8"
            )
            sources = "".join(f"<source>src{i}</source>" for i in range(1, MAX_COBERTURA_SOURCES + 1))
            at_cap = (
                f"<coverage><sources>{sources}</sources><packages><package><classes>"
                '<class name="app.py" filename="app.py">'
                '<lines><line number="1" hits="1"/></lines></class>'
                "</classes></package></packages></coverage>"
            )
            metrics = parse_cobertura_xml(at_cap, root)
            self.assertIn(f"src{MAX_COBERTURA_SOURCES}/app.py", metrics)

            over_cap_sources = sources + f"<source>src{MAX_COBERTURA_SOURCES + 1}</source>"
            over_cap = (
                f"<coverage><sources>{over_cap_sources}</sources><packages><package><classes>"
                '<class name="app.py" filename="app.py">'
                '<lines><line number="1" hits="1"/></lines></class>'
                "</classes></package></packages></coverage>"
            )
            over_metrics = parse_cobertura_xml(over_cap, root)
            self.assertNotIn(f"src{MAX_COBERTURA_SOURCES + 1}/app.py", over_metrics)

    def test_load_coverage_report_resolves_relative_path_from_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            root = Path(tmp).resolve()
            (root / "coverage.info").write_text(
                "SF:src/app.py\nDA:1,1\nLF:1\nLH:1\nend_of_record\n",
                encoding="utf-8",
            )
            old_cwd = os.getcwd()
            os.chdir(other)
            try:
                metrics = load_coverage_report("coverage.info", root)
            finally:
                os.chdir(old_cwd)
            self.assertIn("src/app.py", metrics)
            self.assertTrue(metrics["src/app.py"].is_covered)

    def test_rejects_non_cobertura_root_and_oversized_xml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with self.assertRaises(CoverageReportError):
                parse_cobertura_xml("<notcoverage/>", root)

            oversized_report = root / "huge.xml"
            with oversized_report.open("wb") as handle:
                handle.truncate(MAX_COVERAGE_REPORT_BYTES + 1)
            with self.assertRaises(CoverageReportError):
                load_coverage_report(oversized_report, root)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX mkfifo required")
    def test_load_coverage_report_rejects_fifo_without_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fifo_path = root / "coverage.info"
            os.mkfifo(fifo_path)
            with self.assertRaises(CoverageReportError) as ctx:
                load_coverage_report(fifo_path, root)
            self.assertIn("not a regular file", str(ctx.exception))


class TestScanCliCoverageReportEndToEnd(unittest.TestCase):
    def _run_scan(
        self,
        project_dir: Path,
        extra_args: list[str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            **child_sandbox_env(),
            "AMUSSIS_ROOT": str(project_dir),
            "AMUSSIS_NO_BADGE": "true",
        }
        cmd = [
            sys.executable,
            "-m",
            "amussis",
            "scan",
            "--path",
            str(project_dir),
            "--profile",
            "objective",
            "--no-badge",
            *(extra_args or []),
        ]
        return subprocess.run(
            cmd,
            cwd=str(project_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def _open_test_coverage_files(self, project_dir: Path) -> set[str]:
        state_file = project_dir / ".amussis" / "state.json"
        data = json.loads(state_file.read_text(encoding="utf-8"))
        work_items = data.get("work_items") or data.get("issues") or {}
        return {
            item["file"]
            for item in work_items.values()
            if item.get("detector") == "test_coverage" and item.get("status") == "open"
        }

    def test_end_to_end_lcov_cobertura_and_error_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text(_SAMPLE_APP_PY, encoding="utf-8")

            # 1. Baseline without --coverage-report: src/app.py is flagged as untested
            baseline = self._run_scan(root)
            self.assertEqual(baseline.returncode, 0, msg=baseline.stderr)
            self.assertIn("src/app.py", self._open_test_coverage_files(root))

            # 2. LCOV with LH > 0: src/app.py is credited as tested
            lcov_covered = root / "lcov_covered.info"
            lcov_covered.write_text(
                "SF:src/app.py\nDA:1,1\nDA:2,1\nLF:2\nLH:2\nend_of_record\n",
                encoding="utf-8",
            )
            covered_run = self._run_scan(root, ["--coverage-report", str(lcov_covered)])
            self.assertEqual(covered_run.returncode, 0, msg=covered_run.stderr)
            self.assertNotIn("src/app.py", self._open_test_coverage_files(root))

            # 3. LCOV with LH:0: src/app.py is still flagged as untested
            lcov_zero = root / "lcov_zero.info"
            lcov_zero.write_text(
                "SF:src/app.py\nDA:1,0\nDA:2,0\nLF:2\nLH:0\nend_of_record\n",
                encoding="utf-8",
            )
            zero_run = self._run_scan(root, ["--coverage-report", str(lcov_zero)])
            self.assertEqual(zero_run.returncode, 0, msg=zero_run.stderr)
            self.assertIn("src/app.py", self._open_test_coverage_files(root))

            # 4. Cobertura XML with hits > 0: src/app.py is credited as tested
            cobertura = root / "coverage.xml"
            cobertura.write_text(
                '<?xml version="1.0"?>'
                '<coverage><packages><package name="src"><classes>'
                '<class name="app.py" filename="src/app.py" line-rate="1.0">'
                '<lines><line number="1" hits="3"/></lines>'
                "</class></classes></package></packages></coverage>\n",
                encoding="utf-8",
            )
            xml_run = self._run_scan(root, ["--coverage-report", str(cobertura)])
            self.assertEqual(xml_run.returncode, 0, msg=xml_run.stderr)
            self.assertNotIn("src/app.py", self._open_test_coverage_files(root))

            # 4b. Relative report path resolves against the scanned project root
            relative_run = self._run_scan(root, ["--coverage-report", "coverage.xml"])
            self.assertEqual(relative_run.returncode, 0, msg=relative_run.stderr)
            self.assertNotIn("src/app.py", self._open_test_coverage_files(root))

            # 5. Missing file -> exit 2
            missing_run = self._run_scan(
                root, ["--coverage-report", str(root / "does_not_exist.info")]
            )
            self.assertEqual(missing_run.returncode, 2)

            # 6. XXE/DOCTYPE XML -> exit 2
            xxe_file = root / "xxe.xml"
            xxe_file.write_text(
                '<?xml version="1.0"?><!DOCTYPE coverage><coverage/>',
                encoding="utf-8",
            )
            xxe_run = self._run_scan(root, ["--coverage-report", str(xxe_file)])
            self.assertEqual(xxe_run.returncode, 2)


if __name__ == "__main__":
    unittest.main()
