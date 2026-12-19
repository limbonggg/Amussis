"""Every self-reference must name the one canonical repository owner.

The canonical home of this project is declared once, in ``pyproject.toml``
(``[project.urls].Repository``).  One product constant used to name a
different fork instead: the narrative layer sent issue reports to that
fork's issue tracker.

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
NARRATIVE_CONSTANTS = PACKAGE_ROOT / "intelligence" / "narrative" / "_constants.py"
RELEASE_NOTES_TEMPLATE = REPO_ROOT / "docs" / "development" / "release" / "RELEASE_NOTES_TEMPLATE.md"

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

    Also walks ``docs/`` markdown: release-notes drafts/examples are published
    docs, and four ``citizenadam`` image links there regressed unnoticed
    precisely because nothing covered ``docs/``.
    """
    files: list[Path] = []
    for root in (PACKAGE_ROOT, REPO_ROOT / "docs"):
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


def test_feedback_url_points_at_the_canonical_issue_tracker() -> None:
    """Issue reports must reach the tracker of this repository."""
    canonical = _canonical_repo()
    expected = f"{canonical.url}/issues"
    actual = _module_string_constant(NARRATIVE_CONSTANTS, "_FEEDBACK_URL")
    assert actual == expected, (
        f"the feedback nudge sends users to {actual!r}, "
        f"not to the canonical {expected!r}"
    )


def test_release_notes_template_avatar_comes_from_the_canonical_repo() -> None:
    """The next release notes must embed this repository's logo avatar."""
    canonical = _canonical_repo()
    expected = f"{canonical.raw_base}/main/assets/logo-avatar.svg"
    template = RELEASE_NOTES_TEMPLATE.read_text(encoding="utf-8")
    sources = re.findall(r'<img src="([^"]+)"', template)
    assert sources, "the release-notes template must carry the logo image"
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
