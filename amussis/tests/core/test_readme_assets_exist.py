"""README and release-template image references must resolve to real files.

The README hero and the release-notes template reference brand assets that
are produced and renamed by hand.  A rename or deletion that forgets the
reference ships a broken image on the project's front door, and the
template's URL check only string-compares the address, so it stays green
even when the underlying asset is gone.  This module pins the pairing in
both directions: every asset the README and template name must exist on
disk, and each named asset must be well-formed.

The invariant is derived where it can be: the README is parsed for local
``assets/`` references rather than transcribing a list, so an asset added
later is checked automatically.  The brand family itself is pinned by name
because the release template addresses it on the canonical host, not by a
local path.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
README = REPO_ROOT / "README.md"
RELEASE_TEMPLATE = REPO_ROOT / "dev" / "release" / "RELEASE_NOTES_TEMPLATE.md"

# Brand assets the release template addresses on the canonical host.  These
# are the contract the README hero and the template both depend on.
# Assets referenced from outside the README (release template, hero).
PUBLIC_ASSETS = [
    "assets/logo-lockup.png",
    "assets/logo-avatar.svg",
    "assets/favicon.svg",
]

_LOCAL_ASSET = re.compile(r"""["'( ](assets/[\w./-]+\.(?:png|svg))""")


def _readme_local_assets() -> list[str]:
    """Local ``assets/`` image references inside the README."""
    text = README.read_text(encoding="utf-8")
    found = sorted(set(_LOCAL_ASSET.findall(text)))
    return found


def test_readme_local_asset_references_exist() -> None:
    missing = [
        ref for ref in _readme_local_assets() if not (REPO_ROOT / ref).is_file()
    ]
    assert not missing, f"README references assets that do not exist: {missing}"


def test_brand_assets_exist() -> None:
    missing = [ref for ref in PUBLIC_ASSETS if not (REPO_ROOT / ref).is_file()]
    assert not missing, (
        "public assets referenced by the README and release template are missing: "
        f"{missing}"
    )


def test_release_template_references_existing_brand_asset() -> None:
    text = RELEASE_TEMPLATE.read_text(encoding="utf-8")
    match = re.search(r"assets/[\w./-]+\.(?:svg|png)", text)
    assert match, "release template does not reference a brand svg"
    target = REPO_ROOT / match.group(0)
    assert target.is_file(), (
        f"release template references {match.group(0)} but {target} is missing"
    )


def test_brand_svgs_are_well_formed() -> None:
    for ref in sorted(set(_readme_local_assets()) | set(PUBLIC_ASSETS)):
        path = REPO_ROOT / ref
        if not path.is_file() or path.suffix != ".svg":
            continue
        root = ET.parse(path).getroot()
        assert root.tag.endswith("svg"), f"{ref} root element is not svg"
