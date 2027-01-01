"""Python detector reads share one scan-scoped source text per file.

Historically every detector opened and decoded every file itself (~13 reads
per file across the plugin). Detectors now read through
``read_python_source``: a phase-scoped content map when one is open, the
shared scan cache otherwise. These tests pin the two guarantees that make
that safe — identical bytes for identical files, and measurably fewer reads —
plus the canonicalisation that makes differently-spelled paths hit one entry.
"""

from __future__ import annotations

import textwrap
from collections import Counter
from pathlib import Path

import pytest

import amussis.languages.python._source_cache as source_cache
from amussis.base.discovery.source import disable_file_cache, enable_file_cache
from amussis.base.runtime_state import (
    FileTextCache,
    RuntimeContext,
    runtime_scope,
)
from amussis.languages.python.detectors.coupling_contracts import (
    detect_implicit_mixin_contracts,
)
from amussis.languages.python.detectors.deps import (
    build_dep_graph,
    find_python_dynamic_imports,
)
from amussis.languages.python.detectors.facade import detect_reexport_facades


def _write_pkg(root: Path, count: int) -> None:
    pkg = root / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .impl import helper\n")
    for idx in range(count - 1):
        (pkg / f"mod_{idx}.py").write_text(
            textwrap.dedent(
                f"""\
                VALUE_{idx} = {idx}

                def helper_{idx}():
                    return VALUE_{idx}
                """
            )
        )
    (pkg / "impl.py").write_text("def helper():\n    return 1\n")


@pytest.fixture()
def tiny_scan_runtime(tmp_path):
    """A scan-scoped runtime whose cache budget cannot hold even one file.

    ``FileTextCache`` honours its byte budget honestly, so a corpus that does
    not fit is re-read — the exact pathology a 10k-file scan hits. The
    phase-scoped content map must still collapse the reads to one per file.
    """
    context = RuntimeContext(
        project_root=tmp_path,
        file_text_cache=FileTextCache(max_bytes=1),
    )
    with runtime_scope(context):
        enable_file_cache(runtime=context)
        yield context
        disable_file_cache(runtime=context)


@pytest.fixture()
def count_reads(monkeypatch):
    original = Path.read_bytes
    counts: Counter[str] = Counter()

    def _counting(self: Path, *args, **kwargs):
        counts[str(self)] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", _counting)
    return counts


def _run_coupling_detectors(scan_path: Path):
    """Run the four file-reading detectors of the coupling phase in order."""
    graph = build_dep_graph(scan_path)
    facade_entries, _ = detect_reexport_facades(graph)
    mixin_entries, _ = detect_implicit_mixin_contracts(scan_path)
    dynamic_targets = find_python_dynamic_imports(scan_path, [".py"])
    return facade_entries, mixin_entries, dynamic_targets


def test_detectors_read_each_file_once_inside_source_cache_scope(
    tmp_path, tiny_scan_runtime, count_reads
):
    _write_pkg(tmp_path, count=8)
    file_count = 9  # 8 mod files + __init__ + impl minus overlap

    unscoped = _run_coupling_detectors(tmp_path)
    unscoped_reads = sum(count_reads.values())
    count_reads.clear()

    with source_cache.source_cache_scope(tmp_path):
        scoped = _run_coupling_detectors(tmp_path)
    scoped_reads = sum(count_reads.values())

    assert unscoped[0] == scoped[0]
    assert unscoped[1] == scoped[1]
    assert unscoped[2] == scoped[2]
    assert unscoped_reads > scoped_reads * 2
    assert scoped_reads == len(
        {p for p in count_reads if p.endswith(".py")}
    )
    assert scoped_reads <= file_count + 1


def test_results_identical_through_cache_and_direct(
    tmp_path, tiny_scan_runtime
):
    """Cache-shared reads must deliver byte-identical content to detectors."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "base.py").write_text(
        textwrap.dedent(
            """\
            class RepoMixin:
                def run(self):
                    return self.db + self.cache + self.config
            """
        )
    )

    direct = detect_implicit_mixin_contracts(tmp_path)
    with source_cache.source_cache_scope(tmp_path):
        shared = detect_implicit_mixin_contracts(tmp_path)

    assert direct == shared
    assert len(direct[0]) == 1
    assert direct[0][0]["class"] == "RepoMixin"


def test_relative_and_absolute_spellings_share_one_cache_entry(
    tmp_path, count_reads
):
    """The dependency graph resolves keys absolutely while other detectors
    join relative discovery keys onto the root; both spellings must hit one
    cache entry. A retaining cache is required for the pin: with nothing
    cached the second read re-opens the file either way."""
    context = RuntimeContext(project_root=tmp_path)
    (tmp_path / "solo.py").write_text("x = 1\n")

    with runtime_scope(context):
        enable_file_cache(runtime=context)
        first = source_cache.read_python_source("solo.py")
        second = source_cache.read_python_source(str(tmp_path / "solo.py"))
        disable_file_cache(runtime=context)

    assert first == "x = 1\n"
    assert second == first
    assert sum(count_reads.values()) == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"x = 1\r\n", "x = 1\n"),
        (b"x = 1\r", "x = 1\n"),
    ],
)
def test_read_python_source_normalizes_crlf_and_lone_cr(
    tmp_path, raw, expected, count_reads
):
    context = RuntimeContext(project_root=tmp_path)
    (tmp_path / "solo.py").write_bytes(raw)

    with runtime_scope(context):
        enable_file_cache(runtime=context)
        first = source_cache.read_python_source("solo.py")
        second = source_cache.read_python_source(str(tmp_path / "solo.py"))
        disable_file_cache(runtime=context)

    assert first == expected
    assert second == first
    assert sum(count_reads.values()) == 1


def test_source_cache_scope_releases_the_map_on_exit(tmp_path):
    """The phase map is transient: it must not pin the corpus past the phase."""
    assert source_cache._SOURCE_MAP.get() is None
    with source_cache.source_cache_scope(tmp_path):
        assert source_cache._SOURCE_MAP.get() is not None
    assert source_cache._SOURCE_MAP.get() is None


def test_nested_source_cache_scope_keeps_outer_map(tmp_path):
    """A phase nested inside another must not drop the outer phase's map."""
    _write_pkg(tmp_path, count=3)
    with source_cache.source_cache_scope(tmp_path):
        outer = source_cache._SOURCE_MAP.get()
        with source_cache.source_cache_scope(tmp_path):
            assert source_cache._SOURCE_MAP.get() is outer
        assert source_cache._SOURCE_MAP.get() is outer
    assert source_cache._SOURCE_MAP.get() is None


def test_coupling_phase_still_detects_contracts_when_scoped(tmp_path):
    """End-to-end pin: the scoped coupling phase finds the mixin contract."""
    from amussis.languages.framework import get_lang, make_lang_run

    import amussis.languages.python.phases_runtime as phases_runtime

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "repo.py").write_text(
        textwrap.dedent(
            """\
            class RepoMixin:
                def run(self):
                    return self.db + self.cache + self.config + self.state
            """
        )
    )
    lang = make_lang_run(get_lang("python"))

    issues, potentials = phases_runtime.run_phase_coupling(
        tmp_path, lang, log_fn=lambda *args, **kwargs: None
    )

    coupling = [i for i in issues if i["detector"] == "coupling"]
    assert len(coupling) == 1
    assert coupling[0]["detail"]["required_count"] == 4
    assert "coupling" in potentials
