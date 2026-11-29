"""``apply_file_move``/``apply_directory_move`` must preserve UTF-8 bytes on non-UTF-8 hosts.

These helpers rewrite import lines around a move. Today they read files with
``Path.read_text()`` and no explicit encoding, so the *locale* codec decodes the
payload, while ``safe_write_text`` writes it back as UTF-8. On a host whose
locale is not UTF-8 (``C``/``POSIX`` on Linux, a legacy ANSI codepage on
Windows) a module with non-ASCII content either crashes the move with a
``UnicodeDecodeError`` traceback (ascii) or is silently re-encoded as mojibake
(latin-1 style codecs) — without any error reported to the user.

Both failure modes are simulated here without touching production:

* a subprocess running under a real ``LC_ALL=C`` locale (with UTF-8 mode and
  PEP 538 locale coercion disabled) reproduces the decode crash;
* a latin-1 locale is simulated at the only Python-reachable seam. CPython
  resolves the default text encoding through C-level state, so the ``locale``
  module shims cannot influence ``Path.read_text()`` (see
  ``amussis/tests/state/test_persistence_utf8.py``); forwarding the absent
  ``encoding=`` as the locale codec on ``Path.read_text`` is exactly what a
  latin-1 host does, using the real io machinery. Code that pins
  ``encoding=`` explicitly passes through untouched, so a fixed reader turns
  these tests green.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import amussis.app.commands.move.apply as move_apply_mod

# ── Payloads ────────────────────────────────────────────────────────────────
# Non-ASCII content that survives a correct move byte-for-byte; only the ASCII
# import lines are rewritten.

FILE_SOURCE = (
    "# Café module — naïve notes ✓\n"
    "\n"
    "from old_pkg import thing\n"
    "\n"
    "\n"
    "def greet():\n"
    '    return "¡größe résumé!"\n'
)
FILE_IMPORTER = (
    "# uses the moved module — café\n"
    "\n"
    "from old_pkg import thing\n"
    "\n"
    "print(thing)\n"
)
SELF_CHANGE = ("from old_pkg import thing", "from new_pkg import thing")

DIR_INIT = ""
DIR_B = "def f(x):\n    return x\n"
DIR_A = (
    "# Café module — naïve notes ✓\n"
    "\n"
    "from pkg.b import f\n"
    "\n"
    "\n"
    "def run():\n"
    '    return f("¡größe résumé!")\n'
)
DIR_IMPORTER = (
    "# uses pkg.a — café\n"
    "\n"
    "from pkg.a import run\n"
    "\n"
    "print(run)\n"
)
DIR_INTERNAL_CHANGE = ("from pkg.b import f", "from new_pkg.b import f")
DIR_EXTERNAL_CHANGE = ("from pkg.a import run", "from new_pkg.a import run")

REPO_ROOT = Path(__file__).resolve().parents[3]

# Worker source is ASCII-only; the payload files carry the bytes under test.
_WORKER = '''
"""Run a move under the ambient process locale; report outcome as JSON."""
import base64
import json
import sys
from pathlib import Path

from amussis.app.commands.move.apply import apply_directory_move, apply_file_move

mode, tmp = sys.argv[1], Path(sys.argv[2])
report = {}
try:
    if mode == "file":
        src, dest = tmp / "a.py", tmp / "sub" / "a.py"
        importer = tmp / "user.py"
        apply_file_move(
            str(src),
            str(dest),
            {str(importer): [("from old_pkg import thing", "from new_pkg import thing")]},
            [("from old_pkg import thing", "from new_pkg import thing")],
        )
        report["dest"] = base64.b64encode(dest.read_bytes()).decode()
        report["importer"] = base64.b64encode(importer.read_bytes()).decode()
    elif mode == "dir":
        src, dest = tmp / "pkg", tmp / "new_pkg"
        importer = tmp / "user.py"
        apply_directory_move(
            str(src),
            str(dest),
            src,
            {str(importer): [("from pkg.a import run", "from new_pkg.a import run")]},
            {str(src / "a.py"): [("from pkg.b import f", "from new_pkg.b import f")]},
        )
        report["a"] = base64.b64encode((dest / "a.py").read_bytes()).decode()
        report["b"] = base64.b64encode((dest / "b.py").read_bytes()).decode()
        report["init"] = base64.b64encode((dest / "__init__.py").read_bytes()).decode()
        report["importer"] = base64.b64encode(importer.read_bytes()).decode()
    report["error"] = None
except BaseException as exc:  # the worker must never crash: the parent judges
    report["error"] = type(exc).__name__ + ": " + str(exc)
print(json.dumps(report))
'''


@pytest.fixture
def latin1_default_encoding(monkeypatch: pytest.MonkeyPatch):
    """Simulate a host whose locale codec is ISO-8859-1, not UTF-8."""
    original = Path.read_text

    def read_text_with_locale_default(self, *args, **kwargs):
        if not args and "encoding" not in kwargs:
            kwargs["encoding"] = "iso-8859-1"
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text_with_locale_default)


def _expected(original: str, change: tuple[str, str]) -> bytes:
    return original.replace(change[0], change[1]).encode("utf-8")


def _run_c_locale_worker(mode: str, tmp: Path) -> dict:
    worker = tmp / "_worker.py"
    worker.write_text(_WORKER, encoding="ascii")
    env = os.environ | {
        "LC_ALL": "C",
        "LANG": "C",
        "LANGUAGE": "C",
        # Defeat PEP 538 C-locale coercion and PEP 540 UTF-8 mode so the real
        # locale codec (ANSI_X3.4-1968) is what read_text() resolves to.
        "PYTHONUTF8": "0",
        "PYTHONCOERCECLOCALE": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(REPO_ROOT),
    }
    proc = subprocess.run(
        [sys.executable, str(worker), mode, str(tmp)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"worker exited {proc.returncode}:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ── Silent re-encode corruption (latin-1 style locale codec) ───────────────


def test_apply_file_move_preserves_utf8_bytes_under_non_utf8_locale(
    tmp_path: Path, latin1_default_encoding
) -> None:
    src = tmp_path / "a.py"
    dest = tmp_path / "sub" / "a.py"
    importer = tmp_path / "user.py"
    src.write_bytes(FILE_SOURCE.encode("utf-8"))
    importer.write_bytes(FILE_IMPORTER.encode("utf-8"))

    move_apply_mod.apply_file_move(
        str(src), str(dest), {str(importer): [SELF_CHANGE]}, [SELF_CHANGE]
    )

    assert not src.exists()
    assert dest.read_bytes() == _expected(FILE_SOURCE, SELF_CHANGE), (
        "moved file was re-encoded through the locale codec; "
        f"got {dest.read_bytes()!r}"
    )
    assert importer.read_bytes() == _expected(FILE_IMPORTER, SELF_CHANGE)


def test_apply_directory_move_preserves_utf8_bytes_under_non_utf8_locale(
    tmp_path: Path, latin1_default_encoding
) -> None:
    src = tmp_path / "pkg"
    src.mkdir()
    (src / "__init__.py").write_bytes(DIR_INIT.encode("utf-8"))
    (src / "a.py").write_bytes(DIR_A.encode("utf-8"))
    (src / "b.py").write_bytes(DIR_B.encode("utf-8"))
    importer = tmp_path / "user.py"
    importer.write_bytes(DIR_IMPORTER.encode("utf-8"))

    move_apply_mod.apply_directory_move(
        str(src),
        str(tmp_path / "new_pkg"),
        src,
        {str(importer): [DIR_EXTERNAL_CHANGE]},
        {str(src / "a.py"): [DIR_INTERNAL_CHANGE]},
    )

    dest = tmp_path / "new_pkg"
    assert (dest / "a.py").read_bytes() == _expected(DIR_A, DIR_INTERNAL_CHANGE), (
        "moved module was re-encoded through the locale codec; "
        f"got {(dest / 'a.py').read_bytes()!r}"
    )
    # Untouched files must not be round-tripped through any text codec.
    assert (dest / "b.py").read_bytes() == DIR_B.encode("utf-8")
    assert (dest / "__init__.py").read_bytes() == DIR_INIT.encode("utf-8")
    assert importer.read_bytes() == _expected(DIR_IMPORTER, DIR_EXTERNAL_CHANGE)


# ── Hard failure under a real C locale (subprocess, no monkeypatch) ────────


def test_apply_file_move_survives_c_locale_subprocess(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_bytes(FILE_SOURCE.encode("utf-8"))
    (tmp_path / "user.py").write_bytes(FILE_IMPORTER.encode("utf-8"))

    report = _run_c_locale_worker("file", tmp_path)

    assert report["error"] is None, (
        f"apply_file_move crashed under a C locale: {report['error']}"
    )
    assert base64.b64decode(report["dest"]) == _expected(FILE_SOURCE, SELF_CHANGE)
    assert base64.b64decode(report["importer"]) == _expected(FILE_IMPORTER, SELF_CHANGE)


def test_apply_directory_move_survives_c_locale_subprocess(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_bytes(DIR_INIT.encode("utf-8"))
    (pkg / "a.py").write_bytes(DIR_A.encode("utf-8"))
    (pkg / "b.py").write_bytes(DIR_B.encode("utf-8"))
    (tmp_path / "user.py").write_bytes(DIR_IMPORTER.encode("utf-8"))

    report = _run_c_locale_worker("dir", tmp_path)

    assert report["error"] is None, (
        f"apply_directory_move crashed under a C locale: {report['error']}"
    )
    dest = tmp_path / "new_pkg"
    assert base64.b64decode(report["a"]) == _expected(DIR_A, DIR_INTERNAL_CHANGE)
    assert base64.b64decode(report["b"]) == DIR_B.encode("utf-8")
    assert base64.b64decode(report["init"]) == DIR_INIT.encode("utf-8")
    assert base64.b64decode(report["importer"]) == _expected(
        DIR_IMPORTER, DIR_EXTERNAL_CHANGE
    )
