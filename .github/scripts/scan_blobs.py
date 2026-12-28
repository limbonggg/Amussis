#!/usr/bin/env python3
"""Reject binaries, archives and encoded payloads before they reach `main`.

A committed binary or encoded payload is executable content nobody reviewed.
This gate runs on the pull-request head before anything is merged, through the
pre-commit hook when that hook is installed, and again by CI over the whole
tracked tree.

Standard library only: the CI job that runs it installs nothing first, so a
third-party scanner could not be installed there either.

Policy
------
* Executables, shared libraries, archives and containers that carry
  executable code — ELF, PE, Mach-O, Dalvik, WebAssembly, ZIP, gzip, bzip2,
  xz, 7z, RAR, Java class files and OLE compound files — are always rejected,
  whatever the file is named and whether or not it is registered (a pickled
  object executes on load).
* Other non-text files are accepted only when their sha256 is registered in
  ``.github/blob-allowlist.txt``. With a base ref and
  ``--protect-security-files``, edits to that allowlist, this gate, the CI
  workflows that run it and the pre-commit hook are reported as their own
  finding.
* Text files are accepted up to ``MAX_TEXT_BYTES``. A quoted base64 or hex
  literal longer than ``MAX_ENCODED_RUN`` characters is treated as a smuggled
  payload.
* Symbolic links, NUL-containing files and invalid UTF-8 are rejected: the
  repository holds none of them, so their appearance is a signal rather than a
  false positive. A NUL byte anywhere marks a file binary; NUL is valid UTF-8,
  so the decode check alone is not a text test.

Thresholds are measured against this tree, not guessed: the largest tracked
text file is far below 1 MiB, the largest registered asset below 2 MiB, and the
longest base64-alphabet run far below 512 characters.

Exit codes: 0 clean, 1 findings, 2 configuration error.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from _gitutil import (
    GitError,
    changed_paths,
    git,
    read_blobs,
    read_working_tree,
    repo_root,
    tree_entries,
    working_tree_entries,
)

ALLOWLIST_PATH = ".github/blob-allowlist.txt"

# 1 MiB: ten times the largest tracked text file.
MAX_TEXT_BYTES = 1 << 20
# 2 MiB: above the largest registered asset (1.5 MB).
MAX_ASSET_BYTES = 1 << 21
# 512: six times the longest base64-alphabet run in the tree (85 chars).
MAX_ENCODED_RUN = 512

# Extensions that are never plain text. Values are the reason shown to the
# contributor. These are rejected even when an allowlist entry matches.
BLOCKED_EXTENSIONS = {
    ".a": "static library",
    ".apk": "Android package",
    ".bin": "binary blob",
    ".bz2": "compressed archive",
    ".class": "Java bytecode",
    ".com": "DOS executable",
    ".deb": "Debian package",
    ".dex": "Dalvik executable",
    ".dll": "Windows library",
    ".dmg": "disk image",
    ".drv": "kernel driver",
    ".dylib": "shared library",
    ".ear": "Java archive",
    ".egg": "Python package archive",
    ".elf": "ELF executable",
    ".exe": "executable",
    ".gz": "compressed archive",
    ".iso": "disk image",
    ".jar": "Java archive",
    ".joblib": "serialised object (executes on load)",
    ".ko": "kernel module",
    ".lib": "import library",
    ".msi": "Windows installer",
    ".node": "native addon",
    ".npy": "array blob",
    ".o": "object file",
    ".obj": "object file",
    ".pkl": "pickle (executes on load)",
    ".pickle": "pickle (executes on load)",
    ".pyc": "compiled bytecode",
    ".pyd": "compiled extension",
    ".pyo": "compiled bytecode",
    ".rar": "compressed archive",
    ".rpm": "Red Hat package",
    ".scr": "screen saver executable",
    ".so": "shared library",
    ".sys": "kernel driver",
    ".tar": "archive",
    ".tgz": "compressed archive",
    ".war": "Java archive",
    ".wasm": "WebAssembly module",
    ".whl": "Python wheel",
    ".xz": "compressed archive",
    ".7z": "compressed archive",
    ".zip": "compressed archive",
}

# Byte prefixes that identify a container format regardless of the file name.
# ``allowlistable`` is False for formats that carry executable code, a
# decompression bomb or an opaque object graph: one reviewed asset cannot make
# those safe, so they are rejected before the allowlist is consulted. Image,
# media and document formats stay allowlistable behind a sha256 pin.
SIGNATURES = (
    (b"\x7fELF", "ELF executable", False),
    (b"MZ", "PE executable", False),
    (b"\xfe\xed\xfa\xce", "Mach-O executable", False),
    (b"\xfe\xed\xfa\xcf", "Mach-O executable", False),
    (b"\xce\xfa\xed\xfe", "Mach-O executable", False),
    (b"\xcf\xfa\xed\xfe", "Mach-O executable", False),
    (b"\xca\xfe\xba\xbe", "Mach-O universal or Java class", False),
    (b"dex\n", "Dalvik executable", False),
    (b"\x00asm", "WebAssembly module", False),
    (b"PK\x03\x04", "ZIP archive", False),
    (b"PK\x05\x06", "ZIP archive", False),
    (b"\x1f\x8b", "gzip archive", False),
    (b"BZh", "bzip2 archive", False),
    (b"\xfd7zXZ\x00", "xz archive", False),
    (b"7z\xbc\xaf\x27\x1c", "7z archive", False),
    (b"Rar!\x1a\x07", "RAR archive", False),
    (b"\xd0\xcf\x11\xe0", "OLE compound file", False),
    (b"\x89PNG\r\n\x1a\n", "PNG image", True),
    (b"\xff\xd8\xff", "JPEG image", True),
    (b"GIF87a", "GIF image", True),
    (b"GIF89a", "GIF image", True),
    (b"RIFF", "RIFF container", True),
    (b"%PDF-", "PDF document", True),
    (b"SQLite format 3\x00", "SQLite database", True),
    (b"\x1aE\xdf\xa3", "Matroska container", True),
    (b"OggS", "Ogg container", True),
    (b"ID3", "MP3 audio", True),
)

# Files whose change is itself a finding: they decide what the gate allows and
# when it runs, so an edit belongs in the same review as the binary it admits.
PROTECTED_PATHS = (
    ALLOWLIST_PATH,
    ".github/scripts/scan_blobs.py",
    ".github/workflows/ci.yml",
    ".github/workflows/codeql.yml",
    ".githooks/pre-commit",
)

_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_BASE64_RUN_RE = re.compile(
    r"""(?P<quote>['"])(?P<blob>[A-Za-z0-9+/]{"""
    + str(MAX_ENCODED_RUN)
    + r""",}={0,2})(?P=quote)"""
)


@dataclass(frozen=True)
class Finding:
    path: str
    reason: str
    line: int | None = None

    def render(self) -> str:
        location = f"{self.path}:{self.line}" if self.line else self.path
        return f"{location}: {self.reason}"


Entry = tuple[str, str, str]  # path, mode, object spec


def _entries_for_changes(
    changes: list[tuple[str, str, str]], spec_prefix: str
) -> list[Entry]:
    return [
        (path, mode, f"{spec_prefix}{path}")
        for status, mode, path in changes
        if status[0] in "AMR"
    ]



def _diff_entries(
    root: Path, base: str, head: str
) -> tuple[list[Entry], list[tuple[str, str]]]:
    """(entries added by ``base...head``, every (status, path) change)."""
    changes = changed_paths(root, "--diff-filter=AMRD", f"{base}...{head}")
    entries = _entries_for_changes(changes, f"{head}:")
    return entries, [(status, path) for status, _mode, path in changes]


def _blocked_extension(path: str) -> str | None:
    suffix = Path(path).suffix.lower()
    return BLOCKED_EXTENSIONS.get(suffix)


def _signature(data: bytes) -> tuple[str, bool] | None:
    """(label, allowlistable) for the first matching container signature."""
    head = data[:32]
    for prefix, label, allowlistable in SIGNATURES:
        if head.startswith(prefix):
            return label, allowlistable
    return None


def _decodes_as_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _encoded_literal(text: str) -> tuple[int, str] | None:
    """(line, kind) of the first oversized literal, if any."""
    for match in _BASE64_RUN_RE.finditer(text):
        blob = match.group("blob")
        line = text.count("\n", 0, match.start()) + 1
        kind = "hex literal" if _HEX_RE.match(blob) else "base64 literal"
        return line, f"{kind} of {len(blob)} characters"
    return None


def _registered_asset_findings(
    path: str,
    data: bytes,
    label: str,
    allowlist: dict[str, str],
) -> list[Finding]:
    digest = hashlib.sha256(data).hexdigest()
    registered = allowlist.get(path)
    if registered is None:
        return [
            Finding(
                path,
                f"{label} is not registered in {ALLOWLIST_PATH} "
                f"(sha256 {digest[:12]}...)",
            )
        ]
    if registered != digest:
        return [
            Finding(
                path,
                f"changed {label} no longer matches the registered sha256 "
                f"(registered {registered[:12]}..., now {digest[:12]}...)",
            )
        ]
    size = len(data)
    if size > MAX_ASSET_BYTES:
        return [
            Finding(
                path,
                f"registered asset is {size} bytes, above the {MAX_ASSET_BYTES} byte cap",
            )
        ]
    return []


def _binary_findings(
    path: str, data: bytes, allowlist: dict[str, str]
) -> list[Finding]:
    signature = _signature(data)
    label = signature[0] if signature is not None else "binary content"
    if signature is not None and not signature[1]:
        return [
            Finding(
                path,
                f"{label} is never accepted, whatever the allowlist says",
            )
        ]
    return _registered_asset_findings(path, data, label, allowlist)


def _text_findings(path: str, data: bytes) -> list[Finding]:
    size = len(data)
    if size > MAX_TEXT_BYTES:
        return [
            Finding(
                path,
                f"text file is {size} bytes, above the {MAX_TEXT_BYTES} byte cap",
            )
        ]
    literal = _encoded_literal(data.decode("utf-8"))
    if literal is None:
        return []
    line, kind = literal
    return [Finding(path, f"oversized {kind}", line=line)]


def check_file(
    path: str,
    data: bytes,
    mode: str,
    *,
    allowlist: dict[str, str],
) -> list[Finding]:
    """Findings for one path's content, independent of how it was read."""
    if mode == "120000":
        return [Finding(path, "symbolic link (not plain code)")]

    blocked = _blocked_extension(path)
    if blocked is not None:
        return [Finding(path, f"{Path(path).suffix.lower()} is a {blocked}; never accepted")]

    # NUL anywhere, not just the sampled prefix: NUL is valid UTF-8, so the
    # decode check alone would call a late-NUL payload text.
    if b"\0" not in data and _decodes_as_utf8(data):
        return _text_findings(path, data)
    return _binary_findings(path, data, allowlist)


def load_allowlist(text: str) -> dict[str, str]:
    allowlist: dict[str, str] = {}
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            raise ValueError(
                f"{ALLOWLIST_PATH}:{number}: expected '<sha256>  <path>', got {raw_line!r}"
            )
        digest, path = parts
        if path in allowlist and allowlist[path] != digest:
            raise ValueError(f"{ALLOWLIST_PATH}:{number}: duplicate entry for {path}")
        allowlist[path] = digest
    return allowlist


def _allowlist_text(root: Path, ref: str | None) -> str:
    if ref is None:
        target = root / ALLOWLIST_PATH
        if not target.is_file():
            raise ValueError(f"missing {ALLOWLIST_PATH}")
        return target.read_text(encoding="utf-8")
    try:
        return git(root, "show", f"{ref}:{ALLOWLIST_PATH}").decode("utf-8")
    except GitError as exc:
        raise ValueError(f"{ALLOWLIST_PATH} is missing at {ref}") from exc


def _protected_findings(changes: list[tuple[str, str]]) -> list[Finding]:
    findings = []
    for status, path in changes:
        if not any(path == protected or path.startswith(protected.rstrip("/") + "/") for protected in PROTECTED_PATHS):
            continue
        findings.append(
            Finding(
                path,
                f"changes a file the binary/blob gate depends on ({status}); "
                "a gate-weakening edit is reported here rather than accepted silently",
            )
        )
    return findings


def _entry_specs(entries: list[Entry]) -> list[str]:
    return [spec for _path, _mode, spec in entries]


def _head_ref(rev: str | None) -> str:
    return rev or "HEAD"


def _scan_source(
    root: Path,
    *,
    rev: str | None,
    base: str | None,
    staged: bool,
) -> tuple[list[Entry], list[bytes | None], list[tuple[str, str]]]:
    if staged:
        staged_changes = changed_paths(root, "--cached", "--diff-filter=AMR")
        entries = _entries_for_changes(staged_changes, ":")
        return entries, read_blobs(root, _entry_specs(entries)), []
    if base is not None:
        entries, changes = _diff_entries(root, base, _head_ref(rev))
        return entries, read_blobs(root, _entry_specs(entries)), changes
    if rev is not None:
        entries = tree_entries(root, rev)
        return entries, read_blobs(root, _entry_specs(entries)), []
    entries = working_tree_entries(root)
    contents = read_working_tree(root, [path for path, _mode, _spec in entries])
    return entries, contents, []


def _entry_findings(
    entries: list[Entry],
    contents: list[bytes | None],
    allowlist: dict[str, str],
) -> list[Finding]:
    findings: list[Finding] = []
    for (path, mode, _spec), data in zip(entries, contents, strict=True):
        if data is None:
            findings.append(Finding(path, "could not be read"))
            continue
        findings.extend(check_file(path, data, mode, allowlist=allowlist))
    return findings


def scan(
    root: Path,
    *,
    rev: str | None,
    base: str | None,
    staged: bool,
    allowlist_ref: str | None,
    protect_security_files: bool,
) -> list[Finding]:
    try:
        allowlist = load_allowlist(_allowlist_text(root, allowlist_ref))
    except ValueError as exc:
        raise SystemExit(f"scan_blobs: {exc}") from exc

    entries, contents, changes = _scan_source(
        root, rev=rev, base=base, staged=staged
    )
    findings: list[Finding] = []
    if protect_security_files and changes:
        findings.extend(_protected_findings(changes))
    findings.extend(_entry_findings(entries, contents, allowlist))
    return findings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root", default=".", help="repository root (default: current directory)"
    )
    parser.add_argument(
        "--all", action="store_true", help="scan every tracked file (default)"
    )
    parser.add_argument("--ref", help="scan the tree at this revision")
    parser.add_argument(
        "--base",
        help="scan files added, modified or renamed between this revision and --ref",
    )
    parser.add_argument(
        "--staged", action="store_true", help="scan files staged in the index"
    )
    parser.add_argument(
        "--allowlist-ref",
        help=f"read {ALLOWLIST_PATH} from this revision instead of the working tree",
    )
    parser.add_argument(
        "--protect-security-files",
        action="store_true",
        help="reject changes to the gate, its allowlist or its workflows",
    )
    return parser


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.staged and (args.base or args.ref):
        parser.error("--staged cannot be combined with --ref or --base")
    if args.base and not args.ref:
        parser.error("--base requires --ref")


def _print_findings(findings: list[Finding]) -> None:
    for finding in findings:
        print(finding.render())
        if os.environ.get("GITHUB_ACTIONS") == "true":
            location = f" file={finding.path}"
            if finding.line:
                location += f",line={finding.line}"
            print(f"::error{location}::{finding.reason}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    _validate_args(parser, args)
    root = repo_root(Path(args.root).resolve())
    findings = scan(
        root,
        rev=args.ref,
        base=args.base,
        staged=args.staged,
        allowlist_ref=args.allowlist_ref,
        protect_security_files=args.protect_security_files,
    )
    _print_findings(findings)
    if findings:
        print(f"scan_blobs: {len(findings)} blocking finding(s)")
        return 1
    print("scan_blobs: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
