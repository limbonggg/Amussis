"""External wrapper construction and ``extends``-chain safety for the TypeScript
unused check.

A reference-bearing config whose root file set ``--showConfig`` reports is
compiled through a temporary config outside the scanned tree. This module
builds that wrapper without inventing a file set or a ``rootDir``, and proves
the ``extends`` chain survives an out-of-tree config before one is written.
``unused_config`` re-exports the public names.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from amussis.base.exception_sets import CommandError

_DEFAULT_EXCLUDES = ("node_modules", "bower_components", "jspm_packages")

# Verdicts of inspect_config_chain().
CONFIG_CHAIN_SAFE = "safe"
CONFIG_CHAIN_USES_CONFIG_DIR = "config_dir"
CONFIG_CHAIN_UNRESOLVED = "unresolved"


def _normalize_files(config_dir: Path, raw: Any) -> list[str] | None:
    if not isinstance(raw, list) or not all(
        isinstance(item, str) for item in raw
    ):
        return None
    anchored: list[str] = []
    for item in raw:
        path = Path(item)
        if not path.is_absolute():
            path = config_dir / path
        anchored.append(str(path.resolve()))
    return anchored


def _normalize_patterns(config_dir: Path, raw: Any) -> list[str] | None:
    if not isinstance(raw, list) or not all(
        isinstance(item, str) for item in raw
    ):
        return None
    anchored: list[str] = []
    for item in raw:
        if Path(item).is_absolute():
            anchored.append(os.path.normpath(item))
        else:
            anchored.append(
                os.path.normpath(os.path.join(str(config_dir), item))
            )
    return anchored


def _default_type_roots(config_dir: Path) -> list[str]:
    roots: list[str] = []
    current = config_dir
    while True:
        candidate = current / "node_modules" / "@types"
        if candidate.is_dir():
            roots.append(str(candidate.resolve()))
        parent = current.parent
        if parent == current:
            break
        current = parent
    return roots


def build_wrapper_payload(
    config: Path, effective: dict[str, Any]
) -> dict[str, Any]:
    """Build an external wrapper that preserves original config resolution.

    *effective* is a parsed ``--showConfig`` payload that names the root file
    set; every other config is run directly by the caller. Nothing here
    invents a file set or a ``rootDir``: the wrapper inherits the original
    config through ``extends`` and only pins what an out-of-tree config file
    would otherwise resolve against its own directory.
    """
    config_path = config.resolve()
    config_dir = config_path.parent
    effective_options = effective.get("compilerOptions")
    compiler_options: dict[str, Any] = {
        "noUnusedLocals": True,
        "noUnusedParameters": True,
    }
    if not isinstance(effective_options, dict) or "typeRoots" not in effective_options:
        compiler_options["typeRoots"] = _default_type_roots(config_dir)
    payload: dict[str, Any] = {
        "extends": str(config_path),
        "compilerOptions": compiler_options,
    }
    files = _normalize_files(config_dir, effective.get("files"))
    if files is not None:
        payload["files"] = files
        payload["include"] = []
        payload["exclude"] = []
        return payload
    include = _normalize_patterns(config_dir, effective.get("include"))
    if include is None:
        raise CommandError(
            "tsc --showConfig did not report a usable root file set for "
            f"{config_path}"
        )
    payload["include"] = include
    exclude = _normalize_patterns(config_dir, effective.get("exclude"))
    if exclude is None:
        exclude = [str(config_dir / name) for name in _DEFAULT_EXCLUDES]
    payload["exclude"] = exclude
    return payload


def _consume_string_character(
    text: str,
    index: int,
    out: list[str],
) -> tuple[int, bool]:
    """Consume one character inside a JSON string; return (next index, closed)."""
    char = text[index]
    out.append(char)
    if char == "\\" and index + 1 < len(text):
        out.append(text[index + 1])
        return index + 2, False
    return index + 1, char == '"'


def _skip_line_comment(text: str, index: int) -> int:
    length = len(text)
    while index < length and text[index] not in "\r\n":
        index += 1
    return index


def _skip_block_comment(text: str, index: int) -> int:
    length = len(text)
    while index + 1 < length and not (
        text[index] == "*" and text[index + 1] == "/"
    ):
        index += 1
    return index + 2


def _comment_skip_index(text: str, index: int) -> int:
    """Return the index after a comment starting at *index*, or *index*."""
    if text[index] != "/" or index + 1 >= len(text):
        return index
    marker = text[index + 1]
    if marker == "/":
        return _skip_line_comment(text, index + 2)
    if marker == "*":
        return _skip_block_comment(text, index + 2)
    return index


def _strip_jsonc_comments(text: str) -> str:
    out: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            index, closed = _consume_string_character(text, index, out)
            if closed:
                in_string = False
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        next_index = _comment_skip_index(text, index)
        if next_index != index:
            index = next_index
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _is_trailing_comma(text: str, index: int) -> bool:
    if text[index] != ",":
        return False
    scan = index + 1
    length = len(text)
    while scan < length and text[scan] in " \t\r\n":
        scan += 1
    return scan < length and text[scan] in "}]"


def _strip_trailing_commas(text: str) -> str:
    out: list[str] = []
    index = 0
    length = len(text)
    in_string = False
    while index < length:
        char = text[index]
        if in_string:
            index, closed = _consume_string_character(text, index, out)
            if closed:
                in_string = False
            continue
        if char == '"':
            in_string = True
            out.append(char)
            index += 1
            continue
        if _is_trailing_comma(text, index):
            index += 1
            continue
        out.append(char)
        index += 1
    return "".join(out)


def _read_config(path: Path) -> tuple[dict[str, Any] | None, str]:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None, ""
    cleaned = _strip_trailing_commas(
        _strip_jsonc_comments(raw.lstrip("\ufeff"))
    )
    try:
        data = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError, ValueError):
        data = None
    return (data if isinstance(data, dict) else None), cleaned


def _resolve_extends_file(anchor: Path) -> Path | None:
    """Resolve a relative or absolute specifier to the file it names."""
    if anchor.is_file():
        return anchor
    if anchor.name.endswith(".json"):
        return None
    appended = anchor.with_name(anchor.name + ".json")
    return appended if appended.is_file() else None


def _as_file(path: Path) -> Path | None:
    return path if path.is_file() else None


def _manifest_tsconfig_target(anchor: Path) -> tuple[bool, Path | None]:
    """Return ``(refused, target)`` for a package.json tsconfig declaration."""
    manifest, _ = _read_config(anchor / "package.json")
    if manifest is None or manifest.get("exports") is not None:
        return True, None
    field = manifest.get("tsconfig")
    if not isinstance(field, str) or not field:
        return False, None
    target = anchor / field
    if not target.is_file():
        return False, None
    return False, target


def _resolve_package_anchor(anchor: Path) -> Path | None:
    """Resolve a bare specifier among the files one package location offers."""
    if anchor.name.endswith(".json"):
        return _as_file(anchor)
    appended = anchor.with_name(anchor.name + ".json")
    if appended.is_file():
        return appended
    manifest_path = anchor / "package.json"
    if manifest_path.is_file():
        refused, target = _manifest_tsconfig_target(anchor)
        if refused:
            return None
        if target is not None:
            return target
    return _as_file(anchor / "tsconfig.json")


def _package_root(spec: Path) -> Path:
    """The package directory a bare specifier names, without its subpath."""
    parts = spec.parts
    if len(parts) >= 2 and parts[0].startswith("@"):
        return Path(parts[0], parts[1])
    return Path(parts[0]) if parts else spec


def _resolve_package_extends(base_dir: Path, spec: Path) -> Path | None:
    """Resolve a bare specifier through ``node_modules``, nearest first."""
    root = _package_root(spec)
    for ancestor in (base_dir, *base_dir.parents):
        modules = ancestor / "node_modules"
        manifest_path = modules / root / "package.json"
        if manifest_path.is_file():
            manifest, _ = _read_config(manifest_path)
            if manifest is None or manifest.get("exports") is not None:
                return None
        resolved = _resolve_package_anchor(modules / spec)
        if resolved is not None:
            return resolved
    return None


def _resolve_extends(base_dir: Path, spec: str) -> Path | None:
    """Resolve an ``extends`` specifier the way the compiler resolves it.

    Relative and absolute specifiers name a file: the path itself when it is
    one (an extension-less config file is legal), otherwise the same path
    with ``.json`` appended. Bare specifiers resolve through ``node_modules``
    from *base_dir* upward: the path with ``.json`` appended wins, then a
    ``package.json`` ``tsconfig`` field in the named directory, then
    ``tsconfig.json`` in that directory; an extension-less file is never
    chosen for a bare specifier. A package whose ``package.json`` declares
    ``exports`` resolves through Node's export conditions, which this module
    does not implement.

    ``None`` means the compiler's choice was not found or cannot be proven;
    the caller then refuses to wrap the config.
    """
    raw = Path(spec)
    if spec.startswith(("./", "../", ".\\", "..\\")) or raw.is_absolute():
        return _resolve_extends_file(
            raw if raw.is_absolute() else base_dir / raw
        )
    return _resolve_package_extends(base_dir, raw)


def _safe_resolve_path(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return path


def _extends_specs(extends: object) -> list[str] | None:
    if isinstance(extends, str):
        return [extends]
    if extends is None:
        return []
    if isinstance(extends, list) and all(isinstance(item, str) for item in extends):
        return list(extends)
    return None


def _resolve_extends_specs(
    resolved: Path,
    specs: list[str],
) -> list[Path] | None:
    targets: list[Path] = []
    for spec in specs:
        target = _resolve_extends(resolved.parent, spec) if spec else None
        if target is None:
            return None
        targets.append(target)
    return targets


def inspect_config_chain(config: Path) -> str:
    """Classify the ``extends`` chain of *config* for external-wrapper safety.

    ``CONFIG_CHAIN_USES_CONFIG_DIR``  a config in the chain uses
        ``${configDir}``, which an out-of-tree wrapper re-anchors to its own
        directory.
    ``CONFIG_CHAIN_UNRESOLVED``  a config could not be read or parsed, or an
        ``extends`` target could not be resolved the way the compiler resolves
        it, so the chain's behavior cannot be proven.
    ``CONFIG_CHAIN_SAFE``  every config in the chain was read and none uses
        ``${configDir}``.
    """
    start = _safe_resolve_path(config)
    pending = [start]
    visited: set[Path] = set()
    while pending:
        current = pending.pop()
        resolved = _safe_resolve_path(current)
        if resolved in visited:
            continue
        visited.add(resolved)
        data, cleaned = _read_config(resolved)
        if "${configDir}" in cleaned:
            return CONFIG_CHAIN_USES_CONFIG_DIR
        if not isinstance(data, dict):
            return CONFIG_CHAIN_UNRESOLVED
        specs = _extends_specs(data.get("extends"))
        if specs is None:
            return CONFIG_CHAIN_UNRESOLVED
        targets = _resolve_extends_specs(resolved, specs)
        if targets is None:
            return CONFIG_CHAIN_UNRESOLVED
        pending.extend(targets)
    return CONFIG_CHAIN_SAFE
