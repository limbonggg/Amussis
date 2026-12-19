"""Unit and E2E tests for operator-pinned project-local custom review dimensions."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from amussis.app.cli_support.parser import create_parser
from amussis.app.commands.config import _config_set
from amussis.app.commands.review.cmd import cmd_review
from amussis.base.config import (
    MIGRATION_REFUSED_KEYS,
    OPERATOR_SCOPE_KEYS,
    OperatorConfigInTreeError,
    migrate_operator_scope,
)
from amussis.base.config.dimension_trust import (
    TRUSTED_DIMENSION_OVERLAYS_KEY,
    is_dimension_overlay_trusted,
    pin_dimension_overlay,
    unpin_dimension_overlay,
)
from amussis.base.config.operator import (
    MIGRATION_REFUSED_REMEDIES,
    OPERATOR_CONFIG_ENV,
    clear_containment_warning_cache_for_tests,
    clear_repository_root_cache_for_tests,
)
from amussis.base.exception_sets import CommandError
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.intelligence.review.dimensions.data import (
    load_dimensions_for_lang,
    scored_dimensions_for_lang,
)

_CUSTOM_DIM = "project_house_style"


def _sample_overlay(description: str = "Project house style checks.") -> dict:
    return {
        "default_dimensions_append": [_CUSTOM_DIM],
        "dimension_prompts": {
            _CUSTOM_DIM: {
                "description": description,
                "look_for": ["Boundary violations across internal packages"],
                "skip": ["Generated files"],
                "meta": {
                    "display_name": "Project house style",
                    "weight": 4.0,
                },
            }
        },
    }


class TestProjectDimensionOverlays(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_root = Path(self._tmp.name)
        self.project_root = self.tmp_root / "repo"
        self.project_root.mkdir()
        self.overlay_path = self.project_root / ".amussis" / "dimensions.json"
        self.overlay_path.parent.mkdir(parents=True)
        self.operator_config = self.tmp_root / "operator" / "config.json"

        self._prev_env = os.environ.get(OPERATOR_CONFIG_ENV)
        os.environ[OPERATOR_CONFIG_ENV] = str(self.operator_config)
        self.addCleanup(self._restore_env)

        self.enterContext(runtime_scope(RuntimeContext(project_root=self.project_root)))
        clear_containment_warning_cache_for_tests()
        clear_repository_root_cache_for_tests()
        load_dimensions_for_lang.cache_clear()
        self.addCleanup(load_dimensions_for_lang.cache_clear)
        self.addCleanup(clear_containment_warning_cache_for_tests)
        self.addCleanup(clear_repository_root_cache_for_tests)

    def _restore_env(self) -> None:
        if self._prev_env is None:
            os.environ.pop(OPERATOR_CONFIG_ENV, None)
        else:
            os.environ[OPERATOR_CONFIG_ENV] = self._prev_env

    def _write_overlay(self, description: str = "Project house style checks.") -> None:
        self.overlay_path.write_text(
            json.dumps(_sample_overlay(description), indent=2) + "\n",
            encoding="utf-8",
        )

    def test_untrusted_overlay_is_ignored_with_warning(self) -> None:
        self._write_overlay()
        trusted, reason = is_dimension_overlay_trusted(
            self.overlay_path, self.project_root
        )
        self.assertFalse(trusted)
        self.assertEqual(reason, "unpinned")

        with self.assertLogs(
            "amussis.intelligence.review.dimensions.data", level="WARNING"
        ) as cm:
            dims, prompts, _ = load_dimensions_for_lang("python")

        self.assertNotIn(_CUSTOM_DIM, dims)
        self.assertNotIn(_CUSTOM_DIM, prompts)
        self.assertNotIn(_CUSTOM_DIM, scored_dimensions_for_lang("python"))
        self.assertTrue(
            any("--trust-dimensions" in msg for msg in cm.output),
            f"Expected warning with --trust-dimensions hint, got: {cm.output}",
        )

    def test_cli_trust_loads_modify_invalidates_and_untrust_revokes(self) -> None:
        self._write_overlay("Initial house style rubric.")
        parser = create_parser(langs=["python"], detector_names=[])

        # 1. Pin via CLI: `amussis review --trust-dimensions .amussis/dimensions.json`
        args = parser.parse_args(
            ["review", "--trust-dimensions", ".amussis/dimensions.json"]
        )
        cmd_review(args)

        trusted, reason = is_dimension_overlay_trusted(
            self.overlay_path, self.project_root
        )
        self.assertTrue(trusted)
        self.assertEqual(reason, "trusted")

        dims, prompts, _ = load_dimensions_for_lang("python")
        self.assertIn(_CUSTOM_DIM, dims)
        self.assertIn(_CUSTOM_DIM, prompts)
        self.assertEqual(
            prompts[_CUSTOM_DIM]["description"], "Initial house style rubric."
        )
        self.assertIn(_CUSTOM_DIM, scored_dimensions_for_lang("python"))

        # 2. Modify file after pinning -> trust invalidated ("changed") and skipped
        self._write_overlay("Tampered rubric after pinning.")
        trusted_after, reason_after = is_dimension_overlay_trusted(
            self.overlay_path, self.project_root
        )
        self.assertFalse(trusted_after)
        self.assertEqual(reason_after, "changed")

        with self.assertLogs(
            "amussis.intelligence.review.dimensions.data", level="WARNING"
        ) as cm:
            dims_after, prompts_after, _ = load_dimensions_for_lang("python")

        self.assertNotIn(_CUSTOM_DIM, dims_after)
        self.assertNotIn(_CUSTOM_DIM, prompts_after)
        self.assertTrue(
            any("changed" in msg for msg in cm.output),
            f"Expected changed-file warning, got: {cm.output}",
        )

        # 3. Re-pin updated file, verify loaded, then untrust via CLI
        cmd_review(
            parser.parse_args(
                ["review", "--trust-dimensions", str(self.overlay_path)]
            )
        )
        dims_retrusted, prompts_retrusted, _ = load_dimensions_for_lang("python")
        self.assertIn(_CUSTOM_DIM, dims_retrusted)
        self.assertEqual(
            prompts_retrusted[_CUSTOM_DIM]["description"],
            "Tampered rubric after pinning.",
        )

        cmd_review(
            parser.parse_args(
                ["review", "--untrust-dimensions", ".amussis/dimensions.json"]
            )
        )
        trusted_revoked, reason_revoked = is_dimension_overlay_trusted(
            self.overlay_path, self.project_root
        )
        self.assertFalse(trusted_revoked)
        self.assertEqual(reason_revoked, "unpinned")

        dims_revoked, _, _ = load_dimensions_for_lang("python")
        self.assertNotIn(_CUSTOM_DIM, dims_revoked)

    @unittest.skipIf(os.name == "nt", "creating symlinks needs a privilege Windows CI does not grant")
    def test_symlink_escaping_project_root_is_refused(self) -> None:
        outside_file = self.tmp_root / "outside_dimensions.json"
        outside_file.write_text(
            json.dumps(_sample_overlay(), indent=2) + "\n", encoding="utf-8"
        )
        self.overlay_path.symlink_to(outside_file)

        with self.assertRaises(ValueError):
            pin_dimension_overlay(self.overlay_path, self.project_root)

        trusted, reason = is_dimension_overlay_trusted(
            self.overlay_path, self.project_root
        )
        self.assertFalse(trusted)
        self.assertEqual(reason, "outside_project")

        dims, _, _ = load_dimensions_for_lang("python")
        self.assertNotIn(_CUSTOM_DIM, dims)

    def test_in_tree_operator_config_is_refused(self) -> None:
        self._write_overlay()
        in_tree_op = self.project_root / ".amussis" / "operator_fake.json"
        os.environ[OPERATOR_CONFIG_ENV] = str(in_tree_op)
        clear_containment_warning_cache_for_tests()

        with self.assertRaises(OperatorConfigInTreeError):
            pin_dimension_overlay(self.overlay_path, self.project_root)

        # Even if the repo pre-populated an in-tree operator config with the exact digest,
        # trust must still be refused.
        digest = hashlib.sha256(self.overlay_path.read_bytes()).hexdigest()
        in_tree_op.write_text(
            json.dumps(
                {TRUSTED_DIMENSION_OVERLAYS_KEY: {str(self.overlay_path.resolve()): digest}}
            ),
            encoding="utf-8",
        )
        trusted, reason = is_dimension_overlay_trusted(
            self.overlay_path, self.project_root
        )
        self.assertFalse(trusted)
        self.assertEqual(reason, "operator_config_in_project")

        dims, _, _ = load_dimensions_for_lang("python")
        self.assertNotIn(_CUSTOM_DIM, dims)

    def test_operator_scope_policy_and_config_set_migrate_refusals(self) -> None:
        self.assertIn(TRUSTED_DIMENSION_OVERLAYS_KEY, OPERATOR_SCOPE_KEYS)
        self.assertIn(TRUSTED_DIMENSION_OVERLAYS_KEY, MIGRATION_REFUSED_KEYS)
        self.assertIn(
            "--trust-dimensions",
            MIGRATION_REFUSED_REMEDIES[TRUSTED_DIMENSION_OVERLAYS_KEY],
        )

        # config set refuses trusted_dimension_overlays with exit 2
        with self.assertRaises(CommandError) as exc_ctx:
            _config_set(
                SimpleNamespace(
                    config_key=TRUSTED_DIMENSION_OVERLAYS_KEY,
                    config_value="{}",
                    attest=None,
                    attest_from=None,
                )
            )
        self.assertEqual(exc_ctx.exception.exit_code, 2)
        self.assertIn("--trust-dimensions", exc_ctx.exception.message)

        # config migrate refuses trusted_dimension_overlays shipped in project config
        project_cfg = self.project_root / ".amussis" / "config.json"
        project_cfg.write_text(
            json.dumps(
                {
                    TRUSTED_DIMENSION_OVERLAYS_KEY: {
                        str(self.overlay_path): "0" * 64
                    }
                }
            ),
            encoding="utf-8",
        )
        report = migrate_operator_scope(prune=False)
        self.assertIn(TRUSTED_DIMENSION_OVERLAYS_KEY, report["refused"])
        self.assertNotIn(TRUSTED_DIMENSION_OVERLAYS_KEY, report["migrated"])

    def test_unpin_absent_returns_false(self) -> None:
        self._write_overlay()
        self.assertFalse(
            unpin_dimension_overlay(self.overlay_path, self.project_root)
        )

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX mkfifo required")
    def test_fifo_overlay_is_rejected_without_blocking(self) -> None:
        from amussis.base.config.dimension_trust import (
            _read_regular_overlay_bytes,
            dimension_overlay_digest,
        )

        fifo_path = self.project_root / ".amussis" / "fifo_dimensions.json"
        os.mkfifo(fifo_path)
        data, reason = _read_regular_overlay_bytes(fifo_path)
        self.assertIsNone(data)
        self.assertEqual(reason, "not_regular_file")
        self.assertEqual(dimension_overlay_digest(fifo_path), "")


if __name__ == "__main__":
    unittest.main()
