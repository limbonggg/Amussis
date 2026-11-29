"""Every self-reference must name the one canonical repository owner.

The canonical home of this project is declared once, in ``pyproject.toml``
(``[project.urls].Repository``).  Two product constants used to name a
different fork instead: ``amussis update-skill`` downloaded the skill
overlays from that fork's ``raw.githubusercontent.com`` tree -- so users
installed documentation from a repository this project does not ship -- and
the narrative layer sent issue reports to that fork's issue tracker.

The invariant is derived, never transcribed: the owner and the repository name
are read out of ``pyproject.toml`` and compared against every self-reference
the shipped package makes, so a constant added or edited later fails the suite
instead of shipping a second home for the project.
"""

from __future__ import annotations

import ast
import functools
import re
import tomllib
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parents[3]

PACKAGE_ROOT = REPO_ROOT / "amussis"
UPDATE_SKILL_CMD = PACKAGE_ROOT / "app" / "commands" / "update_skill" / "cmd.py"
NARRATIVE_CONSTANTS = PACKAGE_ROOT / "intelligence" / "narrative" / "_constants.py"
RELEASE_NOTES_TEMPLATE = REPO_ROOT / "dev" / "release" / "RELEASE_NOTES_TEMPLATE.md"

# A link to *this* project on GitHub, in the web form or the raw form.  The
# repository name has to be this project's own name, so links to third-party
# projects (``github.com/kucherenko/jscpd``) never match.  GitHub paths are
# case-insensitive, so the canonical spelling (``Amussis``) and a lowercase
# spelling must both be checked rather than only the spelling used today.
_SELF_REFERENCE = re.compile(
    r"https://(?:github\.com|raw\.githubusercontent\.com)/"
    r"(?P<owner>[A-Za-z0-9._-]+)/(?i:amussis)(?=/|\b)"
)
_GITHUB_REPO_URL = re.compile(
    r"https://github\.com/(?P<owner>[A-Za-z0-9._-]+)/(?P<name>[A-Za-z0-9._-]+)"
)


class CanonicalRepo(NamedTuple):
    """The one repository this project lives in, as declared in pyproject."""

    url: str
    owner: str
    name: str

    @property
    def raw_base(self) -> str:
        """Base URL for raw file downloads from this repository."""
        return f"https://raw.githubusercontent.com/{self.owner}/{self.name}"


@functools.lru_cache(maxsize=1)
def _project_urls() -> dict[str, str]:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    urls = data["project"]["urls"]
    return {str(key): str(value) for key, value in urls.items()}


@functools.lru_cache(maxsize=1)
def _canonical_repo() -> CanonicalRepo:
    """Return the canonical repository declared in ``[project.urls].Repository``."""
    repository = _project_urls()["Repository"].rstrip("/")
    match = _GITHUB_REPO_URL.fullmatch(repository)
    assert match is not None, (
        "[project.urls].Repository is not a plain GitHub repository URL: "
        f"{repository!r}"
    )
    return CanonicalRepo(
        url=repository,
        owner=match.group("owner"),
        name=match.group("name"),
    )


def _owner_of(url: str) -> str | None:
    """Return the GitHub owner named by ``url``, or ``None`` if it names none."""
    match = _GITHUB_REPO_URL.match(url)
    return match.group("owner") if match else None


def _module_string_constant(path: Path, name: str) -> str:
    """Return the module-level string constant ``name`` as written in ``path``."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        else:
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == name for target in targets
        ):
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        raise AssertionError(f"{name} in {path} is not a plain string literal")
    raise AssertionError(f"{name} is not assigned at module level in {path}")


def _shipped_files() -> list[Path]:
    """Every source and document file the package ships, test trees excluded.

    Also walks ``dev/`` markdown: release-notes drafts/examples are published
    docs, and four ``citizenadam`` mascot links there regressed unnoticed
    precisely because nothing covered ``dev/``.
    """
    files: list[Path] = []
    for root in (PACKAGE_ROOT, REPO_ROOT / "dev"):
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".md"}:
                continue
            if "tests" in path.relative_to(root).parts:
                continue
            files.append(path)
    return sorted(files)


def test_pyproject_urls_name_one_owner() -> None:
    """The canonical owner is declared once; every pyproject URL agrees."""
    canonical = _canonical_repo()
    urls = _project_urls()
    owners = {
        key: _owner_of(urls[key]) for key in ("Homepage", "Repository", "Issues")
    }
    assert set(owners.values()) == {canonical.owner}, (
        f"pyproject [project.urls] names owners {owners}; "
        f"the canonical owner is {canonical.owner!r}"
    )


def test_update_skill_installs_bundled_overlays_and_downloads_nothing() -> None:
    """``update-skill`` must ship its overlays inside the wheel.

    The command used to fetch them over HTTPS from ``raw.githubusercontent.com``
    -- which meant a pinned install received text written for whatever was on
    ``main``, and every interface failed outright once the URL stopped being
    anonymously readable. Both halves of that contract are now pinned: the
    resource package the content comes from, and the absence of any network
    machinery that could quietly come back.
    """
    assert _module_string_constant(UPDATE_SKILL_CMD, "RESOURCE_PACKAGE") == (
        "amussis.data.global"
    )

    source = UPDATE_SKILL_CMD.read_text(encoding="utf-8")
    for stale in ("_RAW_BASE", "_download", "_ssl_context", "urllib", "import ssl"):
        assert stale not in source, (
            f"update-skill still names {stale!r}; the skill documents are read "
            "out of the installed package, never fetched"
        )

    # The bundled directory is what `make sync-docs` repopulates, so the
    # resource package the constant names must actually hold the documents.
    bundled = PACKAGE_ROOT / "data" / "global"
    assert (bundled / "SKILL.md").is_file(), "the base skill document must ship"
    for overlay in ("AMP.md", "CLAUDE.md", "CODEX.md", "COPILOT.md", "CURSOR.md",
                    "DROID.md", "GEMINI.md", "HERMES.md", "OPENCODE.md",
                    "QWEN.md", "ROVODEV.md", "WINDSURF.md"):
        assert (bundled / overlay).is_file(), f"bundled overlay {overlay} is missing"


def test_feedback_url_points_at_the_canonical_issue_tracker() -> None:
    """Issue reports must reach the tracker of this repository."""
    canonical = _canonical_repo()
    expected = f"{canonical.url}/issues"
    actual = _module_string_constant(NARRATIVE_CONSTANTS, "_FEEDBACK_URL")
    assert actual == expected, (
        f"the feedback nudge sends users to {actual!r}, "
        f"not to the canonical {expected!r}"
    )


def test_release_notes_template_mascot_comes_from_the_canonical_repo() -> None:
    """The next release notes must embed this repository's mascot."""
    canonical = _canonical_repo()
    expected = f"{canonical.raw_base}/main/assets/mascot-no-bg.png"
    template = RELEASE_NOTES_TEMPLATE.read_text(encoding="utf-8")
    sources = re.findall(r'<img src="([^"]+)"', template)
    assert sources, "the release-notes template must carry the mascot image"
    assert sources == [expected], (
        f"the release-notes template embeds {sources}, "
        f"not the canonical {expected!r}"
    )


def test_shipped_package_points_at_the_canonical_owner() -> None:
    """No shipped file may name a second home for this project."""
    canonical = _canonical_repo()
    offenders: list[str] = []
    for path in _shipped_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in _SELF_REFERENCE.finditer(text):
            if match.group("owner") != canonical.owner:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {match.group(0)}")
    assert not offenders, (
        f"shipped files reference an owner other than {canonical.owner!r} "
        "(declared in pyproject [project.urls].Repository):\n" + "\n".join(offenders)
    )
