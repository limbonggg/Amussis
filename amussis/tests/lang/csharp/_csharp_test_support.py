"""Small filesystem fixture builders shared by C# discovery tests."""

from __future__ import annotations

from pathlib import Path


def populate_csharp_build_dirs(
    root: Path, *, main_name: str, main_source: str
) -> None:
    src = root / "src"
    src.mkdir()
    (src / main_name).write_text(main_source, encoding="utf-8")

    obj = root / "obj"
    obj.mkdir()
    (obj / "Generated.cs").write_text("class Generated {}", encoding="utf-8")

    bin_dir = root / "bin"
    bin_dir.mkdir()
    (bin_dir / "Compiled.cs").write_text("class Compiled {}", encoding="utf-8")


__all__ = ["populate_csharp_build_dirs"]
