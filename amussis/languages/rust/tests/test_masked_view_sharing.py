"""Masked/stripped views are computed once per file per scan pass.

Counters on the underlying char-scan primitives prove the dep-graph
build, the review classifiers, and the safety detectors share one
strip+mask per file instead of recomputing per consumer.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from amussis.base.discovery.source import file_cache_scope
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.rust import _source_cache, review, support_strip, support_text
from amussis.languages.rust._source_cache import clear_rust_text_cache
from amussis.languages.rust.detectors.deps import build_dep_graph
from amussis.languages.rust.detectors.safety import _uses_std_sync_locks
from amussis.languages.rust.test_coverage import has_inline_tests, has_testable_logic


@pytest.fixture(autouse=True)
def _clear_cache():
    clear_rust_text_cache()
    yield
    clear_rust_text_cache()


@pytest.fixture
def _counting(monkeypatch):
    counts = {"strip": 0, "mask": 0}
    real_strip = support_strip._strip_rust_comments_impl
    real_mask = support_strip.mask_rust_string_literals_preserve_lines

    def counting_strip(text, *, preserve_lines=False):
        counts["strip"] += 1
        return real_strip(text, preserve_lines=preserve_lines)

    def counting_mask(content):
        counts["mask"] += 1
        return real_mask(content)

    monkeypatch.setattr(support_strip, "_strip_rust_comments_impl", counting_strip)
    monkeypatch.setattr(
        support_strip, "mask_rust_string_literals_preserve_lines", counting_mask
    )
    monkeypatch.setattr(_source_cache, "strip_rust_comments", counting_strip)
    monkeypatch.setattr(
        _source_cache, "mask_rust_string_literals_preserve_lines", counting_mask
    )
    return counts


def _write_crate(root: Path, files: int = 3) -> None:
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname = "bench"\nversion = "0.1.0"\nedition = "2021"\n'
    )
    (root / "src" / "lib.rs").write_text("pub mod m0;\n")
    for i in range(files):
        body = "\n".join(
            f"pub fn f{j}(x: i32) -> i32 {{ x + {j} }}" for j in range(3)
        )
        (root / "src" / f"m{i}.rs").write_text(
            f"// module {i}\npub fn g{i}() {{}}\n{body}\n"
        )


def test_dep_graph_shares_one_mask_per_file(tmp_path, _counting) -> None:
    _write_crate(tmp_path)
    with runtime_scope(RuntimeContext(project_root=tmp_path)), file_cache_scope():
        build_dep_graph(tmp_path)

    # lib.rs + 3 modules = 4 files; one strip+mask each, no recompute.
    assert _counting["strip"] == 4
    assert _counting["mask"] == 4


def test_review_prepared_view_uses_shared_content_cache(_counting) -> None:
    content = "pub fn f() { let s = \"x\"; }\n"

    first = review._prepared(content)
    second = review._prepared(content)

    assert first == second
    assert _counting["strip"] == 1
    assert _counting["mask"] == 1


def test_support_text_iterators_share_content_cache(_counting) -> None:
    content = "mod foo;\nuse crate::bar;\n"

    support_text.iter_mod_targets(content)
    support_text.iter_use_specs(content)
    support_text.iter_include_files(content)

    assert _counting["strip"] == 1
    assert _counting["mask"] == 1


def test_coverage_classifiers_share_content_cache(_counting) -> None:
    content = "pub fn f() {}\n#[cfg(test)]\nmod tests {}\n"

    assert has_testable_logic("src/lib.rs", content) is True
    assert has_inline_tests("src/lib.rs", content) is True

    assert _counting["strip"] == 1
    assert _counting["mask"] == 1


def test_safety_lock_probe_uses_shared_content_cache(_counting) -> None:
    content = "use std::sync::Mutex;\n"

    assert _uses_std_sync_locks(content) is True
    assert _uses_std_sync_locks(content) is True

    assert _counting["strip"] == 1
