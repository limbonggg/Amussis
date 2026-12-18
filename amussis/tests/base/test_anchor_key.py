"""Unit tests for operator review anchor key file hardening."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from amussis.base.config import OperatorConfigInTreeError
from amussis.base.config.anchor_key import (
    MAX_REVIEW_ANCHOR_KEY_BYTES,
    REVIEW_ANCHOR_KEY_FILENAME,
    clear_anchor_key_warning_cache_for_tests,
    init_review_anchor_key,
    read_operator_anchor_key,
)
from amussis.base.config.operator import (
    clear_containment_warning_cache_for_tests,
    clear_repository_root_cache_for_tests,
)
from amussis.base.runtime_state import RuntimeContext, runtime_scope


class TestAnchorKeyHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_root = Path(self._tmp.name).resolve()
        self.project_root = self.tmp_root / "repo"
        self.project_root.mkdir()
        self.op_dir = self.tmp_root / "operator"
        self.op_dir.mkdir()
        self.op_cfg = self.op_dir / "config.json"

        self.enterContext(runtime_scope(RuntimeContext(project_root=self.project_root)))
        clear_anchor_key_warning_cache_for_tests()
        clear_containment_warning_cache_for_tests()
        clear_repository_root_cache_for_tests()
        self.addCleanup(clear_anchor_key_warning_cache_for_tests)
        self.addCleanup(clear_containment_warning_cache_for_tests)
        self.addCleanup(clear_repository_root_cache_for_tests)

    def test_init_and_read_regular_anchor_key(self) -> None:
        result = init_review_anchor_key(config_path=self.op_cfg)
        self.assertTrue(result.created)
        key = read_operator_anchor_key(config_path=self.op_cfg)
        self.assertIsNotNone(key)
        assert key is not None
        self.assertEqual(len(key), 64)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX mkfifo required")
    def test_read_operator_anchor_key_rejects_fifo_without_blocking(self) -> None:
        fifo_path = self.op_dir / REVIEW_ANCHOR_KEY_FILENAME
        os.mkfifo(fifo_path)
        self.assertIsNone(read_operator_anchor_key(config_path=self.op_cfg))
        with self.assertRaises(PermissionError) as excinfo:
            init_review_anchor_key(config_path=self.op_cfg)
        self.assertIn("non-regular", str(excinfo.exception))

    def test_init_rejects_existing_directory_path(self) -> None:
        key_path = self.op_dir / REVIEW_ANCHOR_KEY_FILENAME
        key_path.mkdir()
        with self.assertRaises(PermissionError) as excinfo:
            init_review_anchor_key(config_path=self.op_cfg)
        self.assertIn("non-regular", str(excinfo.exception))

    @unittest.skipUnless(os.name != "nt", "POSIX symlink creation required")
    def test_init_and_read_reject_symlink_key(self) -> None:
        target = self.tmp_root / "outside.key"
        target.write_text("x" * 64, encoding="utf-8")
        key_path = self.op_dir / REVIEW_ANCHOR_KEY_FILENAME
        os.symlink(target, key_path)

        with self.assertRaises(PermissionError) as excinfo:
            init_review_anchor_key(config_path=self.op_cfg)
        self.assertIn("symlink", str(excinfo.exception))
        self.assertIsNone(read_operator_anchor_key(config_path=self.op_cfg))
        self.assertEqual(target.read_text(encoding="utf-8"), "x" * 64)

    def test_init_refuses_in_tree_operator_config(self) -> None:
        in_tree_cfg = self.project_root / "operator" / "config.json"
        with self.assertRaises(OperatorConfigInTreeError):
            init_review_anchor_key(config_path=in_tree_cfg)
        self.assertFalse(
            (in_tree_cfg.parent / REVIEW_ANCHOR_KEY_FILENAME).exists()
        )

    def test_init_no_overwrite_and_force_rotation(self) -> None:
        first = init_review_anchor_key(config_path=self.op_cfg)
        original = first.path.read_text(encoding="utf-8")
        second = init_review_anchor_key(config_path=self.op_cfg)
        self.assertFalse(second.created)
        self.assertFalse(second.overwritten)
        self.assertFalse(second.repaired)
        self.assertEqual(first.path.read_text(encoding="utf-8"), original)

        rotated = init_review_anchor_key(config_path=self.op_cfg, force=True)
        self.assertTrue(rotated.created)
        self.assertTrue(rotated.overwritten)
        self.assertNotEqual(rotated.path.read_text(encoding="utf-8"), original)

    @unittest.skipUnless(os.name != "nt", "POSIX file mode bits required")
    def test_modes_are_0600_and_loose_existing_mode_is_repaired(self) -> None:
        cfg = self.tmp_root / "nested" / "operator" / "config.json"
        created = init_review_anchor_key(config_path=cfg)
        self.assertEqual(stat.S_IMODE(created.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(created.path.parent.stat().st_mode), 0o700)
        original = created.path.read_text(encoding="utf-8")

        loose_read_mode = 0o600 | stat.S_IRGRP
        os.chmod(created.path, loose_read_mode)
        self.assertIsNone(read_operator_anchor_key(config_path=cfg))

        repaired = init_review_anchor_key(config_path=cfg)
        self.assertFalse(repaired.created)
        self.assertFalse(repaired.overwritten)
        self.assertTrue(repaired.repaired)
        self.assertEqual(stat.S_IMODE(repaired.path.stat().st_mode), 0o600)
        self.assertEqual(repaired.path.read_text(encoding="utf-8"), original)
        self.assertIsNotNone(read_operator_anchor_key(config_path=cfg))

        loose_read_write_mode = 0o600 | stat.S_IRGRP | stat.S_IWGRP
        os.chmod(repaired.path, loose_read_write_mode)
        rotated = init_review_anchor_key(config_path=cfg, force=True)
        self.assertTrue(rotated.overwritten)
        self.assertEqual(stat.S_IMODE(rotated.path.stat().st_mode), 0o600)
        self.assertNotEqual(rotated.path.read_text(encoding="utf-8"), original)
        self.assertIsNotNone(read_operator_anchor_key(config_path=cfg))

    def test_read_rejects_short_oversized_and_valid_keys(self) -> None:
        key_path = self.op_dir / REVIEW_ANCHOR_KEY_FILENAME
        key_path.write_text("k" * 31, encoding="utf-8")
        if os.name != "nt":
            os.chmod(key_path, 0o600)
        self.assertIsNone(read_operator_anchor_key(config_path=self.op_cfg))

        key_path.write_text("k" * 64, encoding="utf-8")
        if os.name != "nt":
            os.chmod(key_path, 0o600)
        self.assertEqual(read_operator_anchor_key(config_path=self.op_cfg), b"k" * 64)

        key_path.write_text(
            "k" * (MAX_REVIEW_ANCHOR_KEY_BYTES + 1),
            encoding="utf-8",
        )
        if os.name != "nt":
            os.chmod(key_path, 0o600)
        self.assertIsNone(read_operator_anchor_key(config_path=self.op_cfg))

    def test_init_review_anchor_key_cleans_temp_file_on_base_exception(self) -> None:
        with mock.patch("amussis.base.config.anchor_key.os.replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                init_review_anchor_key(config_path=self.op_cfg)

        leftovers = list(self.op_dir.glob(f".{REVIEW_ANCHOR_KEY_FILENAME}.*.tmp"))
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
