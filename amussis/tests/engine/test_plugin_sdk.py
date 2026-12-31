"""Unit tests for the Public Detector & Language Plugin SDK."""

from __future__ import annotations

import argparse
import io
import unittest
from collections.abc import Sequence
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError
from unittest import mock

from amussis.app.commands.plugins import cmd_plugins
from amussis.sdk import (
    DETECTOR_ENTRYPOINT_GROUP,
    LANGUAGE_ENTRYPOINT_GROUP,
    SDK_API_VERSION,
    DetectorPlugin,
    LanguageAdapterPlugin,
    PluginFinding,
    PluginManifest,
    discover_entrypoint_plugins,
    validate_plugin_manifest,
)


class _FakeEntryPoint:
    """Minimal stand-in for importlib.metadata.EntryPoint."""

    def __init__(
        self,
        name: str,
        value: str,
        group: str,
        payload: object = None,
        *,
        exc: Exception | None = None,
    ) -> None:
        self.name = name
        self.value = value
        self.group = group
        self._payload = payload
        self._exc = exc
        self.load_calls = 0

    def load(self) -> object:
        self.load_calls += 1
        if self._exc is not None:
            raise self._exc
        return self._payload


class _SampleDetector:
    manifest = PluginManifest(
        name="sample-detector",
        version="0.1.0",
        sdk_version="0.1.2",
        kind="detector",
        languages=("python",),
        description="Sample custom detector",
    )

    def run(self, files: Sequence[str], *, root: str) -> Sequence[PluginFinding]:
        return [
            PluginFinding(
                detector=self.manifest.name,
                file=files[0] if files else "app.py",
                line=1,
                summary=f"Checked under {root}",
            )
        ]


class _SampleLanguageAdapter:
    manifest = PluginManifest(
        name="sample-lang",
        version="0.1.0",
        sdk_version="0.1.2",
        kind="language",
        languages=("sample",),
    )
    extensions = (".smp",)

    def detect_files(self, root: str) -> Sequence[str]:
        return [f"{root}/main.smp"]


class _InvalidManifestDetector:
    manifest = PluginManifest(
        name="Invalid Name!",
        version="",
        sdk_version="0.2.0",
        kind="detector",
    )

    def run(self, files: Sequence[str], *, root: str) -> Sequence[PluginFinding]:
        return []


class _NonManifestDetector:
    manifest = "not-a-manifest"

    def run(self, files: Sequence[str], *, root: str) -> Sequence[PluginFinding]:
        return []


class _NotAPlugin:
    pass


class _BrokenPropertyDetector:
    @property
    def manifest(self) -> PluginManifest:
        raise RuntimeError("manifest property exploded")

    def run(self, files: Sequence[str], *, root: str) -> Sequence[PluginFinding]:
        return []


class _NonCallableRunDetector:
    manifest = PluginManifest(
        name="non-callable-detector",
        version="0.1.0",
        sdk_version="0.1.2",
        kind="detector",
    )
    run = 42


class _InvalidLanguageAdapter:
    manifest = PluginManifest(
        name="invalid-language",
        version="0.1.0",
        sdk_version="0.1.2",
        kind="language",
        languages=("sample",),
    )
    extensions = "py"
    detect_files = "not-callable"


class _MismatchedKindDetector:
    manifest = PluginManifest(
        name="wrong-kind-detector",
        version="0.1.0",
        sdk_version="0.1.2",
        kind="language",
    )

    def run(self, files: Sequence[str], *, root: str) -> Sequence[PluginFinding]:
        return []


class _MismatchedKindLanguageAdapter:
    manifest = PluginManifest(
        name="wrong-kind-lang",
        version="0.1.0",
        sdk_version="0.1.2",
        kind="detector",
    )
    extensions = (".wkl",)

    def detect_files(self, root: str) -> Sequence[str]:
        return []


class TestPluginSDK(unittest.TestCase):
    def test_sdk_constants(self) -> None:
        self.assertEqual(SDK_API_VERSION, "0.1.2")
        self.assertEqual(DETECTOR_ENTRYPOINT_GROUP, "amussis.detectors")
        self.assertEqual(LANGUAGE_ENTRYPOINT_GROUP, "amussis.languages")

    def test_plugin_finding_to_work_item_dict_and_immutability(self) -> None:
        detail: dict[str, object] = {"rule": "R001", "count": 2}
        finding = PluginFinding(
            detector="custom_lint",
            file="src/main.py",
            line=42,
            summary="Avoid bare except",
            tier=2,
            confidence="high",
            detail=detail,
        )
        work_item = finding.to_work_item_dict()
        self.assertEqual(
            work_item,
            {
                "detector": "custom_lint",
                "file": "src/main.py",
                "line": 42,
                "summary": "Avoid bare except",
                "tier": 2,
                "confidence": "high",
                "status": "open",
                "detail": {"rule": "R001", "count": 2},
            },
        )
        # Mutating returned detail dict must not affect the finding's detail.
        returned_detail = work_item["detail"]
        self.assertEqual(returned_detail, {"rule": "R001", "count": 2})
        returned_detail["rule"] = "MUTATED"
        self.assertEqual(finding.detail["rule"], "R001")

        with self.assertRaises(FrozenInstanceError):
            finding.line = 99  # type: ignore[misc]

    def test_plugin_finding_detail_is_a_deep_snapshot(self) -> None:
        original: dict[str, object] = {"nested": {"rule": "before"}}
        finding = PluginFinding(
            detector="example",
            file="a.py",
            line=1,
            summary="example",
            detail=original,
        )
        original["nested"] = {"rule": "replaced"}
        original["new"] = 1
        self.assertEqual(finding.detail, {"nested": {"rule": "before"}})

        payload = finding.to_work_item_dict()
        detail = payload["detail"]
        assert isinstance(detail, dict)
        nested = detail["nested"]
        assert isinstance(nested, dict)
        nested["rule"] = "changed"
        self.assertEqual(finding.detail, {"nested": {"rule": "before"}})

    def test_validate_plugin_manifest_valid_cases(self) -> None:
        for manifest in (
            PluginManifest(
                name="my-detector_1",
                version="1.2.3",
                sdk_version="0.1.2",
                kind="detector",
            ),
            PluginManifest(
                name="lang_adapter",
                version="0.4.0",
                sdk_version="0.1.5",
                kind="language",
                languages=("zig",),
            ),
        ):
            self.assertEqual(validate_plugin_manifest(manifest), [])

    def test_validate_plugin_manifest_invalid_cases(self) -> None:
        bad = PluginManifest(
            name="Bad Name!",
            version="   ",
            sdk_version="0.2.0",
            kind="other",  # type: ignore[arg-type]
        )
        errors = validate_plugin_manifest(bad)
        self.assertEqual(len(errors), 4)
        self.assertTrue(any("manifest.name" in e for e in errors))
        self.assertTrue(any("manifest.version" in e for e in errors))
        self.assertTrue(any("manifest.sdk_version" in e for e in errors))
        self.assertTrue(any("manifest.kind" in e for e in errors))

    def test_validate_plugin_manifest_handles_unhashable_kind(self) -> None:
        class UnhashableText(str):
            __hash__ = None

        for bad_kind in ([], {}, None, UnhashableText("bogus")):
            with self.subTest(kind=bad_kind):
                manifest = PluginManifest(
                    name="valid-name",
                    version="0.1.0",
                    sdk_version="0.1.2",
                    kind=bad_kind,  # type: ignore[arg-type]
                )
                errors = validate_plugin_manifest(manifest)
                self.assertEqual(len(errors), 1)
                self.assertIn("manifest.kind", errors[0])
        valid_subclass = PluginManifest(
            name="valid-name",
            version="0.1.0",
            sdk_version="0.1.2",
            kind=UnhashableText("detector"),  # type: ignore[arg-type]
        )
        self.assertEqual(validate_plugin_manifest(valid_subclass), [])

    def test_validate_plugin_manifest_validates_languages_and_description(self) -> None:
        for languages in ("python", ["python"], (12,), ("",)):
            with self.subTest(languages=languages):
                manifest = PluginManifest(
                    name="valid-name",
                    version="0.1.0",
                    sdk_version="0.1.2",
                    kind="detector",
                    languages=languages,  # type: ignore[arg-type]
                )
                errors = validate_plugin_manifest(manifest)
                self.assertEqual(len(errors), 1)
                self.assertIn("manifest.languages", errors[0])

        for description in (None, 42):
            with self.subTest(description=description):
                manifest = PluginManifest(
                    name="valid-name",
                    version="0.1.0",
                    sdk_version="0.1.2",
                    kind="detector",
                    description=description,  # type: ignore[arg-type]
                )
                errors = validate_plugin_manifest(manifest)
                self.assertEqual(len(errors), 1)
                self.assertIn("manifest.description", errors[0])

        valid = PluginManifest(
            name="valid-name",
            version="0.1.0",
            sdk_version="0.1.2",
            kind="language",
            languages=("python",),
            description="",
        )
        self.assertEqual(validate_plugin_manifest(valid), [])

    def test_runtime_checkable_protocols(self) -> None:
        detector = _SampleDetector()
        adapter = _SampleLanguageAdapter()
        self.assertIsInstance(detector, DetectorPlugin)
        self.assertIsInstance(adapter, LanguageAdapterPlugin)
        self.assertNotIsInstance(adapter, DetectorPlugin)
        self.assertNotIsInstance(detector, LanguageAdapterPlugin)
        # The protocol check must discriminate: a bare object implements no member.
        self.assertNotIsInstance(object(), DetectorPlugin)
        self.assertNotIsInstance(_NotAPlugin(), DetectorPlugin)

    def test_discover_entrypoint_plugins_rejects_bare_str_and_bytes(self) -> None:
        for bad_trusted in ("my_plugin", b"my_plugin", bytearray(b"my_plugin")):
            with self.subTest(bad_trusted=bad_trusted):
                with self.assertRaises(TypeError):
                    discover_entrypoint_plugins(trusted_names=bad_trusted)  # type: ignore[arg-type]

    def test_discover_entrypoint_plugins_fail_closed_and_trusted_loading(self) -> None:
        untrusted_ep = _FakeEntryPoint(
            name="untrusted_plugin",
            value="evil_pkg:Plugin",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleDetector,
        )
        trusted_ep = _FakeEntryPoint(
            name="trusted_plugin",
            value="good_pkg:Plugin",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleDetector,
        )
        broken_ep = _FakeEntryPoint(
            name="broken_trusted",
            value="broken_pkg:Plugin",
            group=DETECTOR_ENTRYPOINT_GROUP,
            exc=RuntimeError("boom"),
        )

        with mock.patch(
            "importlib.metadata.entry_points",
            return_value=[untrusted_ep, trusted_ep, broken_ep],
        ) as mocked_eps:
            # Default call (trusted_names=None) must never load anything.
            default_results = discover_entrypoint_plugins()
            self.assertEqual(len(default_results), 3)
            self.assertEqual(untrusted_ep.load_calls, 0)
            self.assertEqual(trusted_ep.load_calls, 0)
            self.assertEqual(broken_ep.load_calls, 0)
            for item in default_results:
                self.assertFalse(item["trusted"])
                self.assertIsNone(item["loaded"])
                self.assertIsNone(item["error"])

            # Explicitly trusting selected names loads only those entry points.
            trusted_results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={"trusted_plugin", "broken_trusted"},
            )
            mocked_eps.assert_called_with(group=DETECTOR_ENTRYPOINT_GROUP)

        self.assertEqual(untrusted_ep.load_calls, 0)
        self.assertEqual(trusted_ep.load_calls, 1)
        self.assertEqual(broken_ep.load_calls, 1)

        by_name = {str(r["name"]): r for r in trusted_results}
        self.assertFalse(by_name["untrusted_plugin"]["trusted"])
        self.assertIsNone(by_name["untrusted_plugin"]["loaded"])
        self.assertIsNone(by_name["untrusted_plugin"]["error"])

        self.assertTrue(by_name["trusted_plugin"]["trusted"])
        self.assertIs(by_name["trusted_plugin"]["loaded"], _SampleDetector)
        self.assertIsNone(by_name["trusted_plugin"]["error"])

        self.assertTrue(by_name["broken_trusted"]["trusted"])
        self.assertIsNone(by_name["broken_trusted"]["loaded"])
        self.assertEqual(by_name["broken_trusted"]["error"], "RuntimeError: boom")

    def test_discover_entrypoint_plugins_validates_protocol_and_manifest(self) -> None:
        wrong_proto = _FakeEntryPoint(
            name="wrong_proto",
            value="pkg:NotAPlugin",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_NotAPlugin(),
        )
        mismatched_group = _FakeEntryPoint(
            name="lang_in_detector_group",
            value="pkg:SampleLang",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleLanguageAdapter(),
        )
        bad_manifest = _FakeEntryPoint(
            name="bad_manifest",
            value="pkg:BadManifest",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_InvalidManifestDetector(),
        )
        non_manifest = _FakeEntryPoint(
            name="non_manifest",
            value="pkg:NonManifest",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_NonManifestDetector(),
        )

        with mock.patch(
            "importlib.metadata.entry_points",
            return_value=[wrong_proto, mismatched_group, bad_manifest, non_manifest],
        ):
            results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={
                    "wrong_proto",
                    "lang_in_detector_group",
                    "bad_manifest",
                    "non_manifest",
                },
            )

        by_name = {str(r["name"]): r for r in results}
        for name in ("wrong_proto", "lang_in_detector_group", "bad_manifest", "non_manifest"):
            self.assertTrue(by_name[name]["trusted"])
            self.assertIsNone(by_name[name]["loaded"])
            self.assertTrue(
                by_name[name]["error"].startswith(("TypeError: ", "ValueError: "))
            )

        self.assertIn("DetectorPlugin", str(by_name["wrong_proto"]["error"]))
        self.assertIn("DetectorPlugin", str(by_name["lang_in_detector_group"]["error"]))
        self.assertIn("invalid plugin manifest", str(by_name["bad_manifest"]["error"]))
        self.assertIn("PluginManifest", str(by_name["non_manifest"]["error"]))

        valid_lang = _FakeEntryPoint(
            name="valid_lang",
            value="pkg:SampleLang",
            group=LANGUAGE_ENTRYPOINT_GROUP,
            payload=_SampleLanguageAdapter(),
        )
        with mock.patch("importlib.metadata.entry_points", return_value=[valid_lang]):
            lang_results = discover_entrypoint_plugins(
                group=LANGUAGE_ENTRYPOINT_GROUP,
                trusted_names={"valid_lang"},
            )
        self.assertEqual(len(lang_results), 1)
        self.assertIs(lang_results[0]["loaded"], valid_lang._payload)
        self.assertIsNone(lang_results[0]["error"])

    def test_discover_isolates_metadata_enumeration_error(self) -> None:
        with mock.patch(
            "importlib.metadata.entry_points",
            side_effect=TypeError("malformed entry_points.txt"),
        ):
            results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={"would_be_trusted"},
            )

        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["trusted"])
        self.assertIsNone(results[0]["loaded"])
        self.assertIn("TypeError", str(results[0]["error"]))
        self.assertIn("malformed entry_points.txt", str(results[0]["error"]))

    def test_discover_isolates_malformed_entry_metadata_and_keeps_good(self) -> None:
        class _BrokenMetadata:
            @property
            def name(self) -> str:
                raise TypeError("bad entry metadata")

        good_ep = _FakeEntryPoint(
            name="good_ep",
            value="good_pkg:Plugin",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleDetector,
        )
        with mock.patch(
            "importlib.metadata.entry_points",
            return_value=[_BrokenMetadata(), good_ep],
        ):
            results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={"good_ep"},
            )

        errors = [r for r in results if r["name"] == "<metadata-error>"]
        good = [r for r in results if r["name"] == "good_ep"]
        self.assertEqual(len(errors), 1)
        self.assertIn("bad entry metadata", str(errors[0]["error"]))
        self.assertEqual(len(good), 1)
        self.assertTrue(good[0]["trusted"])
        self.assertIs(good[0]["loaded"], _SampleDetector)

    def test_discover_rejects_duplicate_entry_point_names_without_loading(self) -> None:
        first = _FakeEntryPoint(
            name="duplicate_plugin",
            value="approved_pkg:Plugin",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleDetector,
        )
        second = _FakeEntryPoint(
            name="duplicate_plugin",
            value="unapproved_pkg:Plugin",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleDetector,
        )
        with mock.patch(
            "importlib.metadata.entry_points",
            return_value=[first, second],
        ):
            results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={"duplicate_plugin"},
            )

        self.assertEqual(first.load_calls, 0)
        self.assertEqual(second.load_calls, 0)
        self.assertEqual(len(results), 2)
        for result in results:
            self.assertFalse(result["trusted"])
            self.assertIsNone(result["loaded"])
            self.assertIn("duplicate entry point name", str(result["error"]))

    def test_plugins_list_surfaces_metadata_error_descriptor(self) -> None:
        buf = io.StringIO()
        with (
            mock.patch(
                "importlib.metadata.entry_points",
                side_effect=TypeError("malformed entry_points metadata"),
            ),
            redirect_stdout(buf),
        ):
            cmd_plugins(argparse.Namespace(plugins_action="list"))

        output = buf.getvalue()
        self.assertIn("[detectors] <metadata-error>", output)
        self.assertIn("TypeError: malformed entry_points metadata", output)

    def test_plugins_list_surfaces_entrypoint_plugins_read_only(self) -> None:
        det_ep = _FakeEntryPoint(
            name="ext_detector",
            value="ext_pkg:MyDetector",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleDetector,
        )
        lang_ep = _FakeEntryPoint(
            name="ext_lang",
            value="ext_pkg:MyLang",
            group=LANGUAGE_ENTRYPOINT_GROUP,
            payload=_SampleLanguageAdapter,
        )

        def fake_entry_points(*, group: str):
            if group == DETECTOR_ENTRYPOINT_GROUP:
                return [det_ep]
            if group == LANGUAGE_ENTRYPOINT_GROUP:
                return [lang_ep]
            return []

        buf = io.StringIO()
        with (
            mock.patch("importlib.metadata.entry_points", side_effect=fake_entry_points),
            redirect_stdout(buf),
        ):
            cmd_plugins(argparse.Namespace(plugins_action="list"))

        output = buf.getvalue()
        self.assertIn("installed entry-point plugins", output)
        self.assertIn("[detectors] ext_detector -> ext_pkg:MyDetector", output)
        self.assertIn("[languages] ext_lang -> ext_pkg:MyLang", output)
        self.assertEqual(det_ep.load_calls, 0)
        self.assertEqual(lang_ep.load_calls, 0)

    def test_discover_isolates_broken_property_during_validation(self) -> None:
        broken_prop = _FakeEntryPoint(
            name="broken_prop",
            value="pkg:BrokenProp",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_BrokenPropertyDetector(),
        )
        good_ep = _FakeEntryPoint(
            name="good_det",
            value="pkg:GoodDet",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_SampleDetector(),
        )
        with mock.patch(
            "importlib.metadata.entry_points",
            return_value=[broken_prop, good_ep],
        ):
            results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={"broken_prop", "good_det"},
            )
        by_name = {str(r["name"]): r for r in results}
        self.assertIsNone(by_name["broken_prop"]["loaded"])
        self.assertEqual(
            by_name["broken_prop"]["error"],
            "RuntimeError: manifest property exploded",
        )
        self.assertIs(by_name["good_det"]["loaded"], good_ep._payload)
        self.assertIsNone(by_name["good_det"]["error"])

    def test_discover_rejects_non_callable_protocol_members(self) -> None:
        bad_detector = _FakeEntryPoint(
            name="non_callable_run",
            value="pkg:NonCallableRun",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_NonCallableRunDetector(),
        )
        with mock.patch(
            "importlib.metadata.entry_points", return_value=[bad_detector]
        ):
            detector_results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={"non_callable_run"},
            )
        self.assertTrue(detector_results[0]["trusted"])
        self.assertIsNone(detector_results[0]["loaded"])
        self.assertIn("run must be callable", str(detector_results[0]["error"]))

        bad_language = _FakeEntryPoint(
            name="bad_language_members",
            value="pkg:InvalidLanguage",
            group=LANGUAGE_ENTRYPOINT_GROUP,
            payload=_InvalidLanguageAdapter(),
        )
        with mock.patch(
            "importlib.metadata.entry_points", return_value=[bad_language]
        ):
            language_results = discover_entrypoint_plugins(
                group=LANGUAGE_ENTRYPOINT_GROUP,
                trusted_names={"bad_language_members"},
            )
        self.assertTrue(language_results[0]["trusted"])
        self.assertIsNone(language_results[0]["loaded"])
        self.assertIn(
            "detect_files must be callable", str(language_results[0]["error"])
        )

    def test_discover_rejects_wrong_language_extensions_shape(self) -> None:
        class _WrongExtensions(_SampleLanguageAdapter):
            extensions = "py"

        bad_language = _FakeEntryPoint(
            name="wrong_extensions",
            value="pkg:WrongExtensions",
            group=LANGUAGE_ENTRYPOINT_GROUP,
            payload=_WrongExtensions(),
        )
        with mock.patch(
            "importlib.metadata.entry_points", return_value=[bad_language]
        ):
            results = discover_entrypoint_plugins(
                group=LANGUAGE_ENTRYPOINT_GROUP,
                trusted_names={"wrong_extensions"},
            )
        self.assertTrue(results[0]["trusted"])
        self.assertIsNone(results[0]["loaded"])
        self.assertIn("extensions", str(results[0]["error"]))

    def test_discover_rejects_manifest_kind_group_mismatch(self) -> None:
        bad_det = _FakeEntryPoint(
            name="bad_det_kind",
            value="pkg:MismatchedKindDetector",
            group=DETECTOR_ENTRYPOINT_GROUP,
            payload=_MismatchedKindDetector(),
        )
        with mock.patch("importlib.metadata.entry_points", return_value=[bad_det]):
            det_results = discover_entrypoint_plugins(
                group=DETECTOR_ENTRYPOINT_GROUP,
                trusted_names={"bad_det_kind"},
            )
        self.assertIsNone(det_results[0]["loaded"])
        self.assertIn("manifest.kind must be 'detector'", str(det_results[0]["error"]))

        bad_lang = _FakeEntryPoint(
            name="bad_lang_kind",
            value="pkg:MismatchedKindLanguageAdapter",
            group=LANGUAGE_ENTRYPOINT_GROUP,
            payload=_MismatchedKindLanguageAdapter(),
        )
        with mock.patch("importlib.metadata.entry_points", return_value=[bad_lang]):
            lang_results = discover_entrypoint_plugins(
                group=LANGUAGE_ENTRYPOINT_GROUP,
                trusted_names={"bad_lang_kind"},
            )
        self.assertIsNone(lang_results[0]["loaded"])
        self.assertIn("manifest.kind must be 'language'", str(lang_results[0]["error"]))


if __name__ == "__main__":
    unittest.main()
