"""Guard: bundled skill docs match docs/, and docs/scoring.md matches the code.

The first half is byte identity between the runtime docs (`docs/SKILL.md` and
`docs/scoring.md`) and `amussis/data/global/`. The second half pins the two
paragraphs of `docs/scoring.md` that an agent reads before it trusts a score --
the strict-mode exemption and the synthesized denominator -- to the constant,
the predicate and the persisted payload that actually implement them.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from amussis.app.skill_docs import SKILL_VERSION, SKILL_VERSION_RE
from amussis.engine._scoring.policy.core import (
    VERIFIED_RESOLUTION_KINDS,
    is_failure,
)
from amussis.engine.contracts.zones import (
    COMMON_ZONE_RULES,
    ZONE_POLICIES,
    zone_removes_findings,
)

DOCS_DIR = Path(__file__).resolve().parents[3] / "docs"
DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "global"
PACKAGE_DIR = Path(__file__).resolve().parents[2]


_BUNDLED_DOCS = ("SKILL.md", "scoring.md")


def _overlay_files() -> list[str]:
    return list(_BUNDLED_DOCS)


@pytest.mark.parametrize("filename", _overlay_files())
def test_bundled_matches_docs(filename: str) -> None:
    docs_content = (DOCS_DIR / filename).read_text(encoding="utf-8")
    bundled_path = DATA_DIR / filename
    assert bundled_path.exists(), f"Missing bundled copy: {filename}"
    assert bundled_path.read_text(encoding="utf-8") == docs_content, (
        f"Bundled {filename} has drifted from docs/{filename}. "
        "Run `make sync-docs` to fix."
    )


def test_no_extra_bundled_files() -> None:
    bundled_names = {path.name for path in DATA_DIR.glob("*.md")}
    extra = bundled_names - set(_BUNDLED_DOCS)
    assert not extra, f"Extra bundled files not in runtime docs: {extra}"


_FIXED_PACKET_NAME = "review_packet_blind.json"


@pytest.mark.parametrize("filename", _overlay_files())
def test_no_overlay_names_a_fixed_blind_packet(filename: str) -> None:
    for label, content in (
        ("docs", (DOCS_DIR / filename).read_text(encoding="utf-8")),
        ("bundled", (DATA_DIR / filename).read_text(encoding="utf-8")),
    ):
        assert _FIXED_PACKET_NAME not in content, (
            f"{label}/{filename} names the fixed blind-packet file "
            f"{_FIXED_PACKET_NAME!r}; the packet is per-run and its path is "
            "published, so point at the printed path instead."
        )


def test_skill_version_matches_the_overlay_stamp() -> None:
    """`SKILL_VERSION` and the stamp in docs/SKILL.md must move together.

    docs/SKILL.md is the single skill document this project ships, and the
    stamp tells a reader which version of it they hold. Nothing else in the
    tree checks that the constant and the comment agree -- this is the only
    pin.
    """
    match = SKILL_VERSION_RE.search((DOCS_DIR / "SKILL.md").read_text(encoding="utf-8"))
    assert match, "docs/SKILL.md carries no amussis-skill-version stamp"
    stamped = int(match.group(1))
    assert stamped == SKILL_VERSION, (
        f"docs/SKILL.md is stamped v{stamped} but SKILL_VERSION is "
        f"{SKILL_VERSION}; bump both together or the shipped document "
        "misreports its version."
    )


_SCORING_DOC = DOCS_DIR / "scoring.md"
_KIND_TABLE_HEADER = "| `resolution_kind` |"
_STRICT_BULLET_PREFIX = "- **Strict:**"
_BLANKET_STRICT_CLAIM = "`wontfix` and `auto_resolved` issues also count"


def _documented_resolution_kinds() -> list[str]:
    """The first column of the `resolution_kind` table in docs/scoring.md."""
    return [_first_cell(line) for line in _kind_table_rows()]


def _first_cell(row: str) -> str:
    return row.split("|")[1].strip().strip("`")


def _kind_table_rows() -> list[str]:
    lines = _SCORING_DOC.read_text(encoding="utf-8").splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line.startswith(_KIND_TABLE_HEADER)),
        None,
    )
    assert start is not None, "docs/scoring.md documents no `resolution_kind` table"
    rows: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("|"):
            break
        if not set(line) - set("|-: "):
            continue
        rows.append(line)
    return rows


def _kind_row(kind: str) -> str:
    rows = {_first_cell(row): row for row in _kind_table_rows()}
    assert kind in rows, f"docs/scoring.md documents no `{kind}` row"
    return rows[kind]


def _strict_bullet() -> str:
    lines = _SCORING_DOC.read_text(encoding="utf-8").splitlines()
    bullet = next((line for line in lines if line.startswith(_STRICT_BULLET_PREFIX)), None)
    assert bullet is not None, "docs/scoring.md documents no strict-mode bullet"
    return bullet


def test_scoring_doc_tables_exactly_the_verified_resolution_kinds() -> None:
    """Every exempted kind is documented, and no documented kind is invented."""
    documented = _documented_resolution_kinds()
    assert set(documented) == set(VERIFIED_RESOLUTION_KINDS), (
        f"docs/scoring.md tables {sorted(documented)} but "
        f"VERIFIED_RESOLUTION_KINDS is {sorted(VERIFIED_RESOLUTION_KINDS)}; a "
        "kind the merge stamps and the doc omits reads as a strict failure to "
        "every agent following the overlay."
    )
    assert len(documented) == len(set(documented)), f"duplicate rows: {documented}"


def test_scoring_doc_strict_bullet_matches_is_failure() -> None:
    """The bullet is qualified, and the predicate behaves as the paragraph says."""
    bullet = _strict_bullet()
    assert _BLANKET_STRICT_CLAIM not in bullet, (
        "docs/scoring.md reverts to the blanket claim that every `auto_resolved` "
        "finding counts in strict; `is_failure` exempts the verified kinds."
    )
    assert "unless" in bullet, (
        "docs/scoring.md's strict bullet no longer states the exemption; an "
        "agent reading it will report deleted-file findings as recoverable debt."
    )

    for kind in VERIFIED_RESOLUTION_KINDS:
        assert is_failure({"status": "auto_resolved", "resolution_kind": kind}, "strict") is False
        assert is_failure({"status": "auto_resolved", "resolution_kind": kind}, "lenient") is False
    for record in ({"status": "auto_resolved"}, {"status": "auto_resolved", "resolution_kind": None}):
        assert is_failure(record, "strict") is True
        assert is_failure(record, "lenient") is False
    assert is_failure({"status": "auto_resolved", "resolution_kind": "said_so"}, "strict") is True
    for status in ("open", "wontfix", "deferred", "triaged_out"):
        for kind in VERIFIED_RESOLUTION_KINDS:
            assert is_failure({"status": status, "resolution_kind": kind}, "strict") is True
    assert _SCORING_DOC.read_text(encoding="utf-8").count("resolution_kind") >= 2


def test_scoring_doc_denominator_section_matches_the_implementation() -> None:
    """The synthesized-denominator section names the real field, keys and surface."""
    text = _SCORING_DOC.read_text(encoding="utf-8")
    assert "## When a detector reports findings but no denominator" in text, (
        "docs/scoring.md lost the section that explains why a detector with "
        "findings but no potential still scores something."
    )
    assert 'state["scoring_integrity"]' in text, (
        "the persisted field is spelled differently in the overlay than the "
        "code writes it; readers cannot find the record."
    )
    for key in ("degraded", "unscored_detectors", "reason"):
        assert f'"{key}"' in text, f"docs/scoring.md omits scoring_integrity.{key}"
    assert '"detector reported findings without a scan denominator"' in text, (
        "the reason string no longer matches what _update_objective_health writes."
    )
    printers = {
        path.relative_to(PACKAGE_DIR).as_posix()
        for path in (PACKAGE_DIR / "app").rglob("*.py")
        if "show_score_integrity" in path.read_text(encoding="utf-8")
    }
    assert printers == {"app/commands/scan/reporting/integrity_report.py"}, (
        f"`show_score_integrity` is referenced from {sorted(printers)}; update "
        "the overlay's sentence about which command prints the block."
    )
    assert "`status` does not print it" in text, (
        "docs/scoring.md claims `status` prints the Score Integrity block; only "
        "the scan report does, so a reader waits for a warning that never comes."
    )


def test_scoring_doc_zone_row_follows_the_derived_gate() -> None:
    """The `zone_policy` row names the gate predicate and the real path rules.

    `zone set` gates on `zone_removes_findings` -- skip_detectors or
    exclude_from_score, projected into `FINDING_REMOVING_ZONE_VALUES` at import
    time -- precisely so no zone name list can go stale. The overlay row is the
    reader-facing half of that gate: it must point at the predicate rather than
    enumerate names, and the path patterns it lists must be the ones
    `classify_file` actually maps. This row was incomplete from the moment the
    gate widened, which is the drift class the pin exists for.
    """
    row = _kind_row("zone_policy")
    assert "zone_removes_findings" in row, (
        "the overlay's `zone_policy` row no longer names the predicate the "
        "`zone set` gate derives its refusal from; a reader cannot tell which "
        "zones are attested."
    )
    assert "attestation" in row, (
        "the `zone_policy` row must say a finding-removing zone takes an "
        "attestation, or the overlay advertises a lever that refuses to run."
    )
    ungated = {z.value for z in ZONE_POLICIES if not zone_removes_findings(z)}
    assert ungated, "every zone is gated, so the row's ungated claim is false"
    for name in sorted(ungated):
        assert f"`{name}`" in row, (
            f"`{name}` is the ungated zone value but the overlay row does not "
            f"name it; the row claims {sorted(ungated)}."
        )
    documented = set(re.findall(r"`(/[^`]*/)`", row))
    coded = {p for rule in COMMON_ZONE_RULES for p in rule.patterns}
    assert documented == coded, (
        f"docs/scoring.md lists {sorted(documented - coded)} that classify_file "
        f"does not map, and omits {sorted(coded - documented)} that it does"
    )
