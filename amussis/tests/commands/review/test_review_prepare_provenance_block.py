"""Regression pins for the provenance block ``review --prepare`` prints.

PR #13 (0fbc35a, then 832ae0f) made prepare print the exact
``provenance`` object a trusted ``--attested-external`` import requires:
without ``packet_path`` the importer cannot locate the retained packet, and
the kind/runner literals were documented nowhere.  832ae0f then fixed two
defects in that first printing: the path was the packet's absolute resolved
path interpolated raw into a JSON string (invalid JSON wherever the path
carried a backslash, and broken by any workspace move), and kind/runner
were hand-copied literals duplicating the policy constants they must match.

These pins drive the real ``do_prepare`` through the same patched seam the
other prepare tests use, extract the printed block exactly as an operator
would copy it, and hold it to the contract: exact keys, real sha/HMAC,
project-relative portable path, parseable JSON, honest absence without an
anchor key, and kind/runner sourced from the policy constants.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.app.commands.review.prepare import do_prepare
from amussis.intelligence.review.importing.policy import (
    BLIND_PROVENANCE_KIND,
    REVIEW_ANCHOR_ENV,
    packet_hmac_hex,
)

_P_SETUP = "amussis.app.commands.review.prepare.setup_lang_concrete"
_P_BUILD_PAYLOAD = "amussis.app.commands.review.prepare.build_review_packet_payload"
_P_WRITE_QUERY = "amussis.app.commands.review.prepare.write_query"
_P_PROJECT_ROOT = "amussis.intelligence.review.runtime.paths.PROJECT_ROOT"
_P_REVIEW_PACKET_DIR = "amussis.intelligence.review.runtime.paths.REVIEW_PACKET_DIR"

_ANCHOR_KEY = "test-anchor-key-for-provenance-pins-0123456789"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


@contextmanager
def _pinned_packet_dir(tmp_path: Path, packet_dir: Path | None = None):
    """Keep prepare's artifacts inside ``tmp_path`` for the duration.

    Mirrors ``test_review_process_guards_prepare_and_packets``: pin the
    project root and the review-packet directory in the runtime-paths
    module so the stamped blind packet lands under this test's tree and
    the printed ``packet_path`` can be made project-relative against it.
    """
    packet_dir = packet_dir or tmp_path / ".amussis" / "review_packets"
    with (
        patch(_P_PROJECT_ROOT, tmp_path),
        patch(_P_REVIEW_PACKET_DIR, packet_dir),
    ):
        yield packet_dir


def _run_prepare(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    anchor_key: str | None = _ANCHOR_KEY,
    packet_dir: Path | None = None,
    retrospective: bool = False,
) -> tuple[dict, str]:
    """Run ``do_prepare`` hermetically; return (write_query payload, stdout+stderr).

    The anchor-key warning is a diagnostic, so it belongs on stderr
    . The harness
    returns both channels so provenance-block assertions on stdout keep
    their meaning while the warning pin reads stderr.
    """
    if anchor_key is None:
        monkeypatch.delenv(REVIEW_ANCHOR_ENV, raising=False)
    else:
        monkeypatch.setenv(REVIEW_ANCHOR_ENV, anchor_key)
    args = SimpleNamespace(
        path=".",
        dimensions=None,
        retrospective=retrospective,
    )
    captured: dict = {}

    def _fake_write_query(payload):
        captured.update(payload)

    with _pinned_packet_dir(tmp_path, packet_dir):
        with (
            patch(_P_SETUP, return_value=(SimpleNamespace(name="python"), [])),
            patch(
                _P_BUILD_PAYLOAD,
                return_value={
                    "total_files": 3,
                    "dimensions": ["naming_quality"],
                    "investigation_batches": [],
                    "workflow": [],
                    "narrative": {"headline": "x"},
                    "config": {},
                    "prepared_packet_contract": {
                        "path": str(tmp_path),
                        "state_path": str(tmp_path / "state.json"),
                        "dimensions": ["naming_quality"],
                        "config_hash": "contract-hash-internals",
                        "retrospective": retrospective,
                        "retrospective_max_issues": 30,
                        "retrospective_max_batch_items": 20,
                    },
                    # Production stamps this in packet/build.py; the mock
                    # bypasses that seam, so carry it explicitly.
                    "session_baseline": {"scan_count": 0},
                },
            ),
            patch(_P_WRITE_QUERY, side_effect=_fake_write_query),
        ):
            do_prepare(
                args,
                state={},
                lang=SimpleNamespace(name="python"),
                _state_path=None,
                config={},
            )
    _cap = capsys.readouterr()
    return captured, _cap.out + _cap.err


def _extract_provenance_block(out: str) -> tuple[dict, str]:
    """Extract the printed provenance block and parse it as JSON.

    Returns ``(provenance_dict, raw_block_text)``.  The block is printed
    as bare object-member lines, so it is wrapped in braces exactly as it
    would be spliced into an ``issues.json`` payload; a block that is not
    valid JSON fails here, in ``json.loads``.
    """
    plain = _ANSI_RE.sub("", out)
    lines = plain.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if '"provenance": {' in line),
        None,
    )
    assert start is not None, "prepare printed no provenance block"
    end = next(
        i
        for i in range(start + 1, len(lines))
        if lines[i].strip() == "}"
    )
    block_lines = lines[start : end + 1]
    parsed = json.loads("{\n" + "\n".join(block_lines) + "\n}")
    provenance = parsed["provenance"]
    assert isinstance(provenance, dict)
    return provenance, "\n".join(block_lines)


def _expected_runner() -> str:
    # Harness-agnostic: the printed block names the generic external runner.
    return "external"


def test_prepare_prints_exact_provenance_block_when_anchor_set(
    tmp_path, capsys, monkeypatch
):
    """With an anchor key, the printed block carries the real sha/HMAC.

    The values must match the packet prepare actually wrote — recomputed
    here from the retained bytes — because the importer recomputes the
    HMAC over those bytes and joins coverage on the sha; a block carrying
    anything else sends the operator to import a packet that will refuse.
    """
    assert len(_ANCHOR_KEY) >= 32
    captured, out = _run_prepare(tmp_path, capsys, monkeypatch)

    blind_path = Path(captured["blind_packet_path"])
    blind_bytes = blind_path.read_bytes()
    real_sha = hashlib.sha256(blind_bytes).hexdigest()
    real_hmac = packet_hmac_hex(blind_bytes, _ANCHOR_KEY.encode())
    assert captured["blind_packet_sha256"] == real_sha
    assert captured["blind_packet_hmac"] == real_hmac
    assert blind_path.with_suffix(".hmac").read_text().strip() == real_hmac

    provenance, _raw = _extract_provenance_block(out)
    assert set(provenance) == {
        "kind",
        "blind",
        "runner",
        "packet_sha256",
        "packet_hmac",
        "packet_path",
        "retrospective",
        "session_baseline",
    }
    assert out.count('"provenance": {') == 1
    assert provenance["blind"] is True
    assert provenance["packet_sha256"] == real_sha
    assert provenance["packet_hmac"] == real_hmac
    assert provenance["kind"] == BLIND_PROVENANCE_KIND
    assert provenance["runner"] == _expected_runner()
    assert provenance["retrospective"] is False
    assert "Trusted import (--attested-external) needs this exact" in out
    # Query is the blind projection plus operational metadata: no full-packet
    # narrative/contract internals, and the retrospective contract rides the
    # blind bytes bound by SHA/HMAC.
    assert captured["retrospective"] is False
    assert captured["retrospective_max_issues"] == 30
    assert captured["retrospective_max_batch_items"] == 20
    assert "prepared_packet_contract" not in captured
    assert "narrative" not in captured
    assert "contract-hash-internals" not in json.dumps(captured)


def test_printed_packet_path_is_project_relative(tmp_path, capsys, monkeypatch):
    """``packet_path`` is relative to the project root, not absolute.

    Pre-832ae0f prepare printed the packet's absolute resolved path: an
    absolute path breaks attested import as soon as the workspace moves
    between prepare and import, and the importer resolves a relative
    ``packet_path`` against the project root (see policy
    ``_resolve_packet_path``), so the printed value must locate the
    retained packet from the root alone.
    """
    captured, out = _run_prepare(tmp_path, capsys, monkeypatch)
    blind_path = Path(captured["blind_packet_path"])

    provenance, _raw = _extract_provenance_block(out)
    printed_path = Path(provenance["packet_path"])
    assert not printed_path.is_absolute()
    assert printed_path == blind_path.resolve().relative_to(tmp_path.resolve())
    assert (tmp_path.resolve() / printed_path) == blind_path.resolve()
    assert str(tmp_path) not in provenance["packet_path"]


def test_provenance_block_is_parseable_json_when_path_needs_escaping(
    tmp_path, capsys, monkeypatch
):
    """A packet path needing JSON escaping still yields a parseable block.

    On POSIX the packet directory component below carries both a double
    quote and a backslash (legal filename characters there).  On Windows
    a quote cannot appear in a component, but every separator already
    is a backslash needing escaping — exactly how the pre-832ae0f raw
    interpolation produced invalid JSON (``\\U``/``\\p`` are not escapes).
    Either way the escapable characters sit in a subdir *under* the
    project root, so they survive relativization into the printed
    ``packet_path`` (a weird root prefix would be stripped and never
    reach the JSON).  With every value passed through ``json.dumps``
    the printed block parses and the parsed ``packet_path``
    round-trips byte-for-byte.
    """
    on_windows = sys.platform.startswith("win")
    if on_windows:
        packet_dir = tmp_path / "packets"
    else:
        packet_dir = tmp_path / 'pack"ets\\v1'
    captured, out = _run_prepare(
        tmp_path, capsys, monkeypatch, packet_dir=packet_dir
    )
    blind_path = Path(captured["blind_packet_path"])
    assert blind_path.parent == packet_dir

    # json.loads inside the extractor is the pin; the asserts below prove
    # the path really did need escaping (so a raw interpolation could not
    # have produced this block) and that the value round-tripped intact.
    provenance, raw_block = _extract_provenance_block(out)
    expected = str(blind_path.resolve().relative_to(tmp_path.resolve()))
    # Both platforms: a backslash reaches the JSON string (POSIX: the
    # component's own backslash; Windows: the separators) and must be
    # escaped as ``\\`` in the raw block for json.loads to round-trip it.
    assert "\\" in expected
    assert "\\\\" in raw_block
    if not on_windows:
        # A quote in a component is POSIX-only (illegal on Windows); it
        # additionally needs ``\"`` escaping in the raw block.
        assert '"' in expected
        assert '\\"' in raw_block
    assert provenance["packet_path"] == expected
    assert set(provenance) == {
        "kind",
        "blind",
        "runner",
        "packet_sha256",
        "packet_hmac",
        "packet_path",
        "retrospective",
        "session_baseline",
    }


@pytest.mark.parametrize(
    "anchor_key",
    [None, "too-short"],
    ids=["unset", "too-short"],
)
def test_no_provenance_block_without_anchor_key(
    tmp_path, capsys, monkeypatch, anchor_key
):
    """No usable anchor key → no provenance block, and an honest warning.

    A half-block (sha without HMAC, or invented kind/runner values) would
    send the operator to a trusted import that cannot verify; prepare
    must instead say the packet has no HMAC anchor and print nothing
    copyable.  A too-short key is treated as absent, exactly as
    ``review_anchor_key`` treats it at import time.
    """
    captured, out = _run_prepare(
        tmp_path, capsys, monkeypatch, anchor_key=anchor_key
    )

    assert "blind_packet_hmac" not in captured
    assert '"provenance"' not in out
    assert '"packet_path"' not in out
    assert "Trusted import (--attested-external) needs this exact" not in out
    assert "cannot verify via --attested-external" in out
    assert "--operator-attested --attest" in out
    assert "unverified" in out.lower()
    assert "not certified or independent evidence" in out
    assert REVIEW_ANCHOR_ENV in out


def test_retrospective_packet_annotates_provenance_as_not_attested_valid(
    tmp_path, capsys, monkeypatch
):
    captured, out = _run_prepare(
        tmp_path, capsys, monkeypatch, retrospective=True
    )

    assert captured["retrospective"] is True
    assert captured["retrospective_max_issues"] == 30
    assert captured["retrospective_max_batch_items"] == 20
    assert "Trusted import (--attested-external) needs this exact" not in out
    assert "NOT valid for --attested-external" in out
    assert "--no-retrospective" in out
    assert "--operator-attested --attest" in out
    assert "unverified" in out.lower()
    assert "not certified or independent evidence" in out
    # The block is still emitted, annotated, with the honest flag bound.
    provenance, _raw = _extract_provenance_block(out)
    assert provenance["retrospective"] is True


def test_kind_and_runner_come_from_policy_constants(tmp_path, capsys, monkeypatch):
    """Printed kind/runner are the policy constants, via their JSON forms.

    Pre-832ae0f the block hand-copied the literals
    ``"blind_review_batch_import"`` / ``"claude"``; if the policy
    constants ever move, a literal copy silently diverges from what the
    importer accepts.  Pinning the ``json.dumps`` form of each constant
    in the printed output fails the moment the block stops sourcing
    them — and pinning the constants' current values guards the values
    themselves.
    """
    _captured, out = _run_prepare(tmp_path, capsys, monkeypatch)

    assert BLIND_PROVENANCE_KIND == "blind_review_batch_import"
    assert _expected_runner() == "external"
    assert json.dumps(BLIND_PROVENANCE_KIND) in out
    assert json.dumps(_expected_runner()) in out

    provenance, _raw = _extract_provenance_block(out)
    assert provenance["kind"] == BLIND_PROVENANCE_KIND
    assert provenance["runner"] == _expected_runner()
