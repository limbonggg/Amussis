"""Unit tests for canonical integration tiers and the `amussis langs` command."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import unittest
from types import SimpleNamespace

from amussis.app.cli_support.lang_manifest import LANG_NAMES
from amussis.app.commands.langs import _get_tool_labels, cmd_langs
from amussis.cli import create_parser
from amussis.languages.framework import (
    INTEGRATION_TIERS,
    TIER_ORDER,
    all_items,
    available_langs,
    classify_integration_tier,
    format_tier_summary,
    load_all,
    summarize_tiers,
)


def _fake_phase(label: str) -> SimpleNamespace:
    return SimpleNamespace(label=label)


class TestIntegrationTierClassification(unittest.TestCase):
    """Verify canonical tier derivation from real plugin metadata."""

    @classmethod
    def setUpClass(cls) -> None:
        load_all()

    def test_manifest_matches_registry_and_count(self) -> None:
        registered = tuple(sorted(available_langs()))
        self.assertEqual(registered, LANG_NAMES)
        self.assertEqual(len(registered), 31)

    def test_canonical_tiers_for_all_31_registered_languages(self) -> None:
        by_tier: dict[str, set[str]] = {tier: set() for tier in INTEGRATION_TIERS}
        for name, cfg in all_items():
            tier = classify_integration_tier(cfg)
            self.assertIn(tier, by_tier)
            by_tier[tier].add(name)

        self.assertEqual(by_tier["deep"], {"python", "rust", "typescript"})
        self.assertEqual(by_tier["standard"], {"csharp", "cxx", "dart", "gdscript", "go"})
        self.assertEqual(len(by_tier["adapter"]), 23)
        self.assertEqual(
            len(by_tier["deep"]) + len(by_tier["standard"]) + len(by_tier["adapter"]),
            31,
        )

    def test_classification_derives_from_metadata_not_language_name(self) -> None:
        synthetic_deep = SimpleNamespace(
            name="synthetic_alpha",
            integration_depth="full",
            phases=[
                _fake_phase("Structural analysis"),
                _fake_phase("Code smells"),
                _fake_phase("Dead exports"),
                _fake_phase("Layer violations"),
                _fake_phase("Custom linter"),
            ],
        )
        synthetic_standard = SimpleNamespace(
            name="synthetic_beta",
            integration_depth="full",
            phases=[
                _fake_phase("Structural analysis"),
                _fake_phase("Security"),
                _fake_phase("external-lint"),
            ],
        )
        synthetic_adapter = SimpleNamespace(
            name="python",
            integration_depth="standard",
            phases=[
                _fake_phase("Code smells"),
                _fake_phase("A"),
                _fake_phase("B"),
                _fake_phase("C"),
                _fake_phase("D"),
            ],
        )

        self.assertEqual(classify_integration_tier(synthetic_deep), "deep")
        self.assertEqual(classify_integration_tier(synthetic_standard), "standard")
        self.assertEqual(classify_integration_tier(synthetic_adapter), "adapter")

    def test_summarize_and_format_tier_summary(self) -> None:
        configs = [cfg for _, cfg in all_items()]
        counts = summarize_tiers(configs)
        self.assertEqual(counts, {"deep": 3, "standard": 5, "adapter": 23})
        self.assertEqual(
            format_tier_summary(counts),
            "31 languages: 3 deep \u00b7 5 standard \u00b7 23 adapters",
        )
        self.assertEqual(
            format_tier_summary({"deep": 0, "standard": 0, "adapter": 1}),
            "1 language: 0 deep \u00b7 0 standard \u00b7 1 adapter",
        )


class TestCmdLangsOutput(unittest.TestCase):
    """Verify terminal table, JSON payload, tool labels, and parser options."""

    @classmethod
    def setUpClass(cls) -> None:
        load_all()

    def _run_cmd(self, args: argparse.Namespace) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cmd_langs(args)
        return buf.getvalue()

    def test_terminal_output_shows_tiers_bars_tools_and_summary_footer(self) -> None:
        output = self._run_cmd(argparse.Namespace())
        self.assertIn("Language", output)
        self.assertIn("Tier", output)
        self.assertIn("Depth", output)
        self.assertIn("Tools", output)
        self.assertIn("31 languages: 3 deep \u00b7 5 standard \u00b7 23 adapters", output)

        lines = output.splitlines()
        python_line = next(line for line in lines if line.startswith("python "))
        go_line = next(line for line in lines if line.startswith("go "))
        csharp_line = next(line for line in lines if line.startswith("csharp "))
        js_line = next(line for line in lines if line.startswith("javascript "))

        self.assertIn("deep", python_line)
        self.assertIn("\u2588" * 8, python_line)
        self.assertIn("custom detectors", python_line)

        self.assertIn("standard", go_line)
        self.assertIn("\u2588" * 6 + "\u2591" * 2, go_line)
        self.assertIn("golangci-lint, go vet", go_line)

        self.assertIn("standard", csharp_line)
        self.assertIn("native extractors", csharp_line)

        self.assertIn("adapter", js_line)
        self.assertIn("\u2588" * 3 + "\u2591" * 5, js_line)

        # Tier ordering: deep before standard before adapter
        self.assertLess(lines.index(python_line), lines.index(csharp_line))
        self.assertLess(lines.index(go_line), lines.index(js_line))

    def test_json_output_via_json_flag(self) -> None:
        raw = self._run_cmd(argparse.Namespace(json=True, format="json"))
        payload = json.loads(raw)

        self.assertEqual(payload["total"], 31)
        self.assertEqual(payload["tiers"], {"deep": 3, "standard": 5, "adapter": 23})
        self.assertEqual(
            payload["summary"],
            "31 languages: 3 deep \u00b7 5 standard \u00b7 23 adapters",
        )
        languages = payload["languages"]
        self.assertEqual(len(languages), 31)

        # Verify tier ordering is monotonic (deep -> standard -> adapter)
        tier_ranks = [TIER_ORDER[entry["tier"]] for entry in languages]
        self.assertEqual(tier_ranks, sorted(tier_ranks))

        by_name = {entry["name"]: entry for entry in languages}
        self.assertEqual(by_name["python"]["tier"], "deep")
        self.assertEqual(by_name["python"]["depth_score"], 8)
        self.assertEqual(by_name["python"]["depth_max"], 8)
        self.assertEqual(by_name["typescript"]["tier"], "deep")
        self.assertTrue(by_name["typescript"]["has_autofix"])
        self.assertEqual(by_name["rust"]["tier"], "deep")

        for std_lang in ("csharp", "cxx", "dart", "gdscript", "go"):
            self.assertEqual(by_name[std_lang]["tier"], "standard")
            self.assertEqual(by_name[std_lang]["depth_score"], 6)

        self.assertEqual(by_name["go"]["tools"], "golangci-lint, go vet")
        self.assertEqual(by_name["cxx"]["tools"], "cppcheck")
        self.assertEqual(by_name["javascript"]["tier"], "adapter")
        self.assertEqual(by_name["javascript"]["integration_depth"], "shallow")
        self.assertEqual(by_name["javascript"]["depth_score"], 3)
        self.assertEqual(by_name["zig"]["tier"], "adapter")
        zig_depth = by_name["zig"]["integration_depth"]
        self.assertIn(zig_depth, {"standard", "minimal"})
        self.assertEqual(
            by_name["zig"]["depth_score"], 5 if zig_depth == "standard" else 2
        )

        required_keys = {
            "name",
            "tier",
            "integration_depth",
            "depth_score",
            "depth_max",
            "tools",
            "has_autofix",
            "extensions",
            "phase_count",
        }
        for entry in languages:
            self.assertEqual(set(entry.keys()), required_keys)

    def test_json_output_via_format_option(self) -> None:
        raw = self._run_cmd(argparse.Namespace(json=False, format="json"))
        payload = json.loads(raw)
        self.assertEqual(payload["total"], 31)
        self.assertEqual(payload["tiers"]["deep"], 3)

    def test_tool_labels_distinguish_deep_and_standard(self) -> None:
        configs = dict(all_items())
        self.assertEqual(_get_tool_labels(configs["python"]), "custom detectors")
        self.assertEqual(
            _get_tool_labels(configs["rust"]), "custom detectors (auto-fix)"
        )
        self.assertEqual(_get_tool_labels(configs["go"]), "golangci-lint, go vet")
        self.assertEqual(_get_tool_labels(configs["cxx"]), "cppcheck")
        self.assertEqual(_get_tool_labels(configs["csharp"]), "native extractors")

    def test_parser_supports_langs_json_and_format_options(self) -> None:
        parser = create_parser()
        default_args = parser.parse_args(["langs"])
        self.assertEqual(default_args.command, "langs")
        self.assertFalse(default_args.json)
        self.assertEqual(default_args.format, "terminal")

        json_args = parser.parse_args(["langs", "--json"])
        self.assertTrue(json_args.json)

        fmt_args = parser.parse_args(["langs", "--format", "json"])
        self.assertEqual(fmt_args.format, "json")


if __name__ == "__main__":
    unittest.main()
