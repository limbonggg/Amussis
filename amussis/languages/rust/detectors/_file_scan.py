"""Readable-file iteration shared by Rust detectors."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.languages.rust._source_cache import read_rust_text
from amussis.languages.rust.support import RustFileContext, describe_rust_file


def iter_matching_rust_files(
    files: Sequence[str],
    matches: Callable[[RustFileContext], bool],
) -> Iterator[tuple[Path, str, RustFileContext]]:
    """Yield readable Rust files whose context satisfies *matches*."""
    for filepath in files:
        absolute = Path(resolve_path(filepath))
        content = read_rust_text(absolute)
        if content is None:
            continue
        context = describe_rust_file(absolute)
        if not matches(context):
            continue
        yield absolute, content, context
