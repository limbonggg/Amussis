"""Pure contract for project-scoped operator ``zone_overrides``.

The storage seam is ``amussis.base.config.zone_scope``: one envelope shape, one
project identity function, one precedence rule, and strict mutators that never
discard operator data.  These tests drive the helpers directly -- no operator
file, no engine, no CLI -- so a failure names the parsing rule rather than a
command's plumbing.
"""

from __future__ import annotations

import os
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from amussis.base.config.zone_scope import (
    ZoneOverrideConflictError,
    ZoneOverrideFormatError,
    ZoneOverrideNotFoundError,
    ZoneOverrideRemoval,
    ZoneOverrideView,
    adopt_zone_override,
    canonical_project_key,
    read_zone_overrides,
    remove_zone_override,
    write_zone_override,
    zone_overrides_empty,
)


@pytest.fixture()
def projects(tmp_path: Path) -> tuple[Path, Path]:
    """A current checkout and an unrelated one, both resolved roots."""
    current = tmp_path / "current"
    other = tmp_path / "other"
    current.mkdir()
    other.mkdir()
    return current, other


def _v2(projects: dict, global_: dict | None = None) -> dict:
    return {"version": 2, "projects": projects, "global": global_ or {}}


def _symlink_loop(tmp_path: Path) -> Path:
    """A bucket key that cannot resolve, for crash-totality tests."""
    first = tmp_path / "loop-a"
    second = tmp_path / "loop-b"
    try:
        first.symlink_to(second)
        second.symlink_to(first)
    except (OSError, NotImplementedError):  # pragma: no cover - Windows ACLs
        pytest.skip("symlinks unavailable on this platform")
    return first


# ===========================================================================
# identity
# ===========================================================================


class TestCanonicalProjectKey:
    def test_resolves_dotdot_aliases_to_one_identity(self, projects):
        current, _other = projects
        alias = current / "nested" / ".."
        assert canonical_project_key(alias) == canonical_project_key(current)

    def test_uses_resolved_absolute_path(self, projects):
        current, _other = projects
        assert canonical_project_key(current) == os.path.normcase(
            str(current.resolve())
        )

    def test_symlink_spelling_selects_the_same_identity(self, projects, tmp_path):
        current, _other = projects
        link = tmp_path / "checkout-link"
        try:
            link.symlink_to(current, target_is_directory=True)
        except (OSError, NotImplementedError):  # pragma: no cover - Windows ACLs
            pytest.skip("symlinks unavailable on this platform")
        assert canonical_project_key(link) == canonical_project_key(current)


# ===========================================================================
# reads
# ===========================================================================


class TestReadZoneOverrides:
    def test_none_is_a_clean_empty_view(self, projects):
        current, _other = projects
        view = read_zone_overrides(None, project_root=current)
        assert view == ZoneOverrideView({}, {}, {}, {}, {}, {})

    @pytest.mark.parametrize("raw", [[], "vendor", 5, True, 3.14])
    def test_non_object_root_is_reported_not_fatal(self, projects, raw):
        current, _other = projects
        view = read_zone_overrides(raw, project_root=current)
        assert view.effective == {}
        assert "root" in view.malformed
        assert "expected an object" in view.malformed["root"]

    def test_legacy_flat_map_stays_global(self, projects):
        current, other = projects
        raw = {"src/a.py": "vendor", "src/b.py": "test"}

        view = read_zone_overrides(raw, project_root=current)

        assert view.legacy == raw
        assert view.global_ == {}, "legacy entries are not the v2 global bucket"
        assert view.project == {}
        assert view.effective == raw
        assert view.malformed == {}
        # Same document from the other checkout: still the same global answer.
        assert read_zone_overrides(raw, project_root=other).effective == raw

    def test_v2_project_entry_shadows_global_for_current_root(self, projects):
        current, _other = projects
        root = canonical_project_key(current)
        raw = _v2(
            {root: {"src/a.py": "generated"}},
            {"src/a.py": "vendor", "src/b.py": "test"},
        )

        view = read_zone_overrides(raw, project_root=current)

        assert view.project == {"src/a.py": "generated"}
        assert view.global_ == {"src/a.py": "vendor", "src/b.py": "test"}
        assert view.legacy == {}
        assert view.effective == {
            "src/a.py": "generated",
            "src/b.py": "test",
        }
        assert view.malformed == {}

    def test_other_project_bucket_is_disclosed_not_applied(self, projects):
        current, other = projects
        other_root = canonical_project_key(other)
        raw = _v2({other_root: {"src/a.py": "vendor"}})

        view = read_zone_overrides(raw, project_root=current)

        assert view.effective == {}
        assert view.project == {}
        assert view.other_projects == {other_root: {"src/a.py": "vendor"}}

    def test_alias_bucket_key_selects_the_current_project(self, projects):
        """A hand-edited ``..``/symlink spelling must not orphan the bucket."""
        current, _other = projects
        alias = str(current / "nested" / "..")
        raw = _v2({alias: {"src/a.py": "vendor"}})

        view = read_zone_overrides(raw, project_root=current)

        assert view.project == {"src/a.py": "vendor"}
        assert view.effective == {"src/a.py": "vendor"}
        assert view.other_projects == {}

    def test_canonical_spelling_wins_an_alias_conflict(self, projects):
        """One identity, two values: the spelling this build writes wins."""
        current, _other = projects
        root = canonical_project_key(current)
        alias = str(current / "nested" / "..")
        raw = _v2(
            {
                alias: {"src/a.py": "vendor", "src/b.py": "test"},
                root: {"src/a.py": "generated"},
            }
        )

        view = read_zone_overrides(raw, project_root=current)

        assert view.project == {"src/a.py": "generated", "src/b.py": "test"}
        assert view.effective == {"src/a.py": "generated", "src/b.py": "test"}

    def test_relative_bucket_key_is_not_a_project_identity(self, projects):
        """A bucket that cannot name a checkout is disclosed, never selected."""
        current, _other = projects
        raw = _v2({"relative/dir": {"src/a.py": "vendor"}})

        view = read_zone_overrides(raw, project_root=current)

        assert view.project == {}
        assert view.effective == {}
        assert view.other_projects == {
            "relative/dir": {"src/a.py": "vendor"}
        }

    def test_symlink_loop_bucket_key_never_crashes(self, projects, tmp_path):
        """``Path.resolve`` raises RuntimeError for loops on some Pythons.

        A hand-edited project key must not be able to take down
        ``load_config`` (and therefore scan) through the parser.
        """
        current, _other = projects
        loop = _symlink_loop(tmp_path)
        raw = _v2({str(loop): {"src/a.py": "vendor"}})

        view = read_zone_overrides(raw, project_root=current)

        assert view.project == {}
        assert view.effective == {}
        assert list(view.other_projects.values()) == [
            {"src/a.py": "vendor"}
        ]
        assert view.malformed == {}

    def test_empty_project_buckets_are_not_disclosed(self, projects):
        current, other = projects
        raw = _v2({canonical_project_key(current): {}, canonical_project_key(other): {}})
        view = read_zone_overrides(raw, project_root=current)
        assert view == ZoneOverrideView({}, {}, {}, {}, {}, {})

    def test_unknown_version_quarantines_the_whole_envelope(self, projects):
        """A schema we cannot interpret must not change a score by guesswork."""
        current, _other = projects
        raw = {
            "version": 3,
            "projects": {canonical_project_key(current): {"src/a.py": "generated"}},
            "global": {"src/b.py": "vendor"},
        }

        view = read_zone_overrides(raw, project_root=current)

        assert view.effective == {}
        assert view.project == {}
        assert view.global_ == {}
        assert "version" in view.malformed
        assert "unsupported zone_overrides version 3" in view.malformed["version"]

    @pytest.mark.parametrize("version", [1, 0, -2, "2", True, 2.0, None])
    def test_non_v2_versions_are_unknown(self, projects, version):
        current, _other = projects
        raw = {"version": version, "global": {"src/a.py": "vendor"}}
        view = read_zone_overrides(raw, project_root=current)
        assert view.effective == {}
        assert "version" in view.malformed

    def test_malformed_bucket_keeps_parsable_entries(self, projects):
        current, _other = projects
        root = canonical_project_key(current)
        raw = _v2(
            {
                root: {"src/a.py": 7, "src/b.py": "vendor"},
                "not-a-mapping": [],
            }
        )

        view = read_zone_overrides(raw, project_root=current)

        assert view.project == {"src/b.py": "vendor"}
        assert view.effective == {"src/b.py": "vendor"}
        assert any("src/a.py" in where for where in view.malformed)
        assert any("not-a-mapping" in where for where in view.malformed)

    def test_malformed_global_keeps_project_entries(self, projects):
        current, _other = projects
        root = canonical_project_key(current)
        raw = {
            "version": 2,
            "projects": {root: {"src/a.py": "generated"}},
            "global": ["vendor"],
        }

        view = read_zone_overrides(raw, project_root=current)

        assert view.effective == {"src/a.py": "generated"}
        assert "global" in view.malformed

    def test_unknown_envelope_key_is_reported_but_valid_entries_apply(
        self, projects
    ):
        current, _other = projects
        raw = {
            "version": 2,
            "projects": {canonical_project_key(current): {"src/a.py": "generated"}},
            "global": {},
            "comment": "hand edit",
        }

        view = read_zone_overrides(raw, project_root=current)

        assert view.effective == {"src/a.py": "generated"}
        assert any("comment" in where for where in view.malformed)

    def test_envelope_keys_without_version_are_not_legacy_paths(self, projects):
        current, _other = projects
        raw = {"global": {"src/a.py": "vendor"}}

        view = read_zone_overrides(raw, project_root=current)

        assert view.effective == {}
        assert "version" in view.malformed

    def test_legacy_paths_named_like_reserved_keys_still_apply(self, projects):
        """An upgrade must not drop a path a file happens to be named after."""
        current, _other = projects
        raw = {"global": "vendor", "projects": "test"}

        view = read_zone_overrides(raw, project_root=current)

        assert view.legacy == raw
        assert view.global_ == {}
        assert view.effective == raw
        assert view.malformed == {}

    def test_legacy_version_path_is_a_path_not_an_envelope(self, projects):
        """A root file named ``version`` is a zone entry, not a format marker."""
        current, _other = projects
        raw = {"version": "vendor", "src/a.py": "test"}

        view = read_zone_overrides(raw, project_root=current)

        assert view.legacy == raw
        assert view.global_ == {}
        assert view.effective == raw
        assert view.malformed == {}

    def test_string_version_beside_a_bucket_is_an_unknown_envelope(
        self, projects
    ):
        """A nested bucket cannot be a legacy zone, so the marker is real."""
        current, _other = projects
        raw = {
            "version": "2",
            "projects": {
                canonical_project_key(current): {"src/a.py": "vendor"}
            },
        }

        view = read_zone_overrides(raw, project_root=current)

        assert view.effective == {}
        assert view.project == {}
        assert "version" in view.malformed
        assert "unsupported zone_overrides version '2'" in (
            view.malformed["version"]
        )

    def test_read_does_not_mutate_the_document(self, projects):
        current, _other = projects
        raw = _v2(
            {canonical_project_key(current): {"src/a.py": "generated"}},
            {"src/b.py": "vendor"},
        )
        before = {
            "version": 2,
            "projects": {
                canonical_project_key(current): {"src/a.py": "generated"}
            },
            "global": {"src/b.py": "vendor"},
        }

        read_zone_overrides(raw, project_root=current)

        assert raw == before

    def test_returned_maps_are_independent_copies(self, projects):
        current, _other = projects
        raw = _v2(
            {canonical_project_key(current): {"src/a.py": "generated"}},
            {"src/b.py": "vendor"},
        )

        view = read_zone_overrides(raw, project_root=current)
        view.effective["src/a.py"] = "mutated"
        view.project["src/extra.py"] = "vendor"

        again = read_zone_overrides(raw, project_root=current)
        assert again.effective == {
            "src/a.py": "generated",
            "src/b.py": "vendor",
        }


# ===========================================================================
# writes
# ===========================================================================


class TestWriteZoneOverride:
    def test_legacy_document_is_normalised_without_rebinding(self, projects):
        current, _other = projects
        raw = {"src/legacy.py": "vendor"}

        document = write_zone_override(
            raw, "src/new.py", "test", project_root=current
        )

        assert document == {
            "version": 2,
            "projects": {canonical_project_key(current): {"src/new.py": "test"}},
            "global": {"src/legacy.py": "vendor"},
        }
        assert raw == {"src/legacy.py": "vendor"}, "readers never mutate storage"
        assert (
            read_zone_overrides(document, project_root=current).effective[
                "src/legacy.py"
            ]
            == "vendor"
        )

    def test_none_becomes_an_empty_envelope_with_one_entry(self, projects):
        current, _other = projects
        document = write_zone_override(None, "src/a.py", "vendor", project_root=current)
        assert document == _v2(
            {canonical_project_key(current): {"src/a.py": "vendor"}}
        )

    def test_legacy_path_named_like_a_reserved_key_is_normalised_as_a_path(
        self, projects
    ):
        current, _other = projects
        raw = {"global": "vendor", "projects": "test"}

        document = write_zone_override(
            raw, "src/a.py", "test", project_root=current
        )

        assert document["global"] == {"global": "vendor", "projects": "test"}
        assert document["projects"] == {
            canonical_project_key(current): {"src/a.py": "test"}
        }

    def test_legacy_version_path_is_normalised_as_a_path(self, projects):
        """A root file named ``version`` must survive an explicit write."""
        current, _other = projects
        raw = {"version": "vendor", "src/a.py": "test"}

        document = write_zone_override(
            raw, "src/b.py", "test", project_root=current
        )

        assert document["global"] == {
            "version": "vendor",
            "src/a.py": "test",
        }
        assert document["projects"] == {
            canonical_project_key(current): {"src/b.py": "test"}
        }

    def test_set_shadows_a_global_entry_without_removing_it(self, projects):
        current, _other = projects
        raw = _v2({}, {"src/a.py": "vendor"})

        document = write_zone_override(
            raw, "src/a.py", "generated", project_root=current
        )

        assert document["global"] == {"src/a.py": "vendor"}
        assert document["projects"] == {
            canonical_project_key(current): {"src/a.py": "generated"}
        }

    def test_write_in_one_project_never_touches_another_bucket(self, projects):
        current, other = projects
        current_root = canonical_project_key(current)
        other_root = canonical_project_key(other)
        raw = _v2(
            {
                current_root: {"src/a.py": "vendor"},
                other_root: {"src/a.py": "generated"},
            }
        )

        document = write_zone_override(
            raw, "src/b.py", "test", project_root=current
        )

        assert document["projects"][other_root] == {"src/a.py": "generated"}
        assert document["projects"][current_root] == {
            "src/a.py": "vendor",
            "src/b.py": "test",
        }

    def test_write_folds_an_alias_bucket_into_the_canonical_one(self, projects):
        """A set must not leave ``root/../root`` behind to shadow it later."""
        current, _other = projects
        root = canonical_project_key(current)
        alias = str(current / "nested" / "..")
        raw = _v2({alias: {"src/a.py": "vendor"}})

        document = write_zone_override(
            raw, "src/b.py", "test", project_root=current
        )

        assert set(document["projects"]) == {root}
        assert document["projects"][root] == {
            "src/a.py": "vendor",
            "src/b.py": "test",
        }

    def test_write_conflicting_alias_defers_to_the_canonical_value(self, projects):
        current, _other = projects
        root = canonical_project_key(current)
        alias = str(current / "nested" / "..")
        raw = _v2(
            {
                alias: {"src/a.py": "vendor"},
                root: {"src/a.py": "generated"},
            }
        )

        document = write_zone_override(
            raw, "src/b.py", "test", project_root=current
        )

        assert set(document["projects"]) == {root}
        assert document["projects"][root]["src/a.py"] == "generated"

    def test_write_keeps_relative_bucket_keys_untouched(self, projects):
        """A relative key cannot name the current root, so it is not folded."""
        current, _other = projects
        root = canonical_project_key(current)
        raw = _v2({"relative/dir": {"src/a.py": "vendor"}})

        document = write_zone_override(
            raw, "src/b.py", "test", project_root=current
        )

        assert document["projects"]["relative/dir"] == {"src/a.py": "vendor"}
        assert document["projects"][root] == {"src/b.py": "test"}

    def test_write_leaves_a_symlink_loop_bucket_alone(self, projects, tmp_path):
        """An unresolvable key cannot be this project, so it is not folded."""
        current, _other = projects
        root = canonical_project_key(current)
        loop = _symlink_loop(tmp_path)
        raw = _v2({str(loop): {"src/a.py": "vendor"}})

        document = write_zone_override(
            raw, "src/b.py", "test", project_root=current
        )

        assert document["projects"][root] == {"src/b.py": "test"}
        remaining = {
            key: value
            for key, value in document["projects"].items()
            if key != root
        }
        assert list(remaining.values()) == [{"src/a.py": "vendor"}]

    @pytest.mark.parametrize(
        "raw",
        [
            {"version": 3, "projects": {}, "global": {}},
            {"version": "2", "projects": {}, "global": {}},
            {"version": 2, "projects": {}, "global": {}, "note": "x"},
            {"version": 2, "projects": [], "global": {}},
            {"version": 2, "projects": {}, "global": None},
            {"version": 2, "projects": {"/p": {"a.py": 3}}, "global": {}},
            {"global": {"a.py": "vendor"}},
            {"a.py": None},
            ["not", "a", "mapping"],
        ],
    )
    def test_strict_writes_refuse_what_they_cannot_keep(self, projects, raw):
        current, _other = projects
        with pytest.raises(ZoneOverrideFormatError):
            write_zone_override(raw, "src/a.py", "vendor", project_root=current)

    @pytest.mark.parametrize(
        ("key", "zone"),
        [("", "vendor"), ("src/a.py", ""), ("src/a.py", None), (None, "vendor")],
    )
    def test_rejects_empty_or_non_string_arguments(self, projects, key, zone):
        current, _other = projects
        with pytest.raises(ValueError):
            write_zone_override(None, key, zone, project_root=current)


# ===========================================================================
# removals
# ===========================================================================


class TestRemoveZoneOverride:
    def test_removing_project_entry_reveals_global(self, projects):
        current, _other = projects
        root = canonical_project_key(current)
        raw = _v2(
            {root: {"src/a.py": "generated", "src/b.py": "test"}},
            {"src/a.py": "vendor"},
        )

        removal = remove_zone_override(raw, "src/a.py", project_root=current)

        assert isinstance(removal, ZoneOverrideRemoval)
        assert removal.removed_project == "generated"
        assert removal.removed_global is None
        assert removal.remaining_global == "vendor"
        assert removal.document["global"] == {"src/a.py": "vendor"}
        assert removal.document["projects"][root] == {"src/b.py": "test"}
        assert (
            read_zone_overrides(removal.document, project_root=current).effective[
                "src/a.py"
            ]
            == "vendor"
        )

    def test_removing_last_project_entry_prunes_the_bucket(self, projects):
        current, other = projects
        current_root = canonical_project_key(current)
        other_root = canonical_project_key(other)
        raw = _v2(
            {
                current_root: {"src/a.py": "generated"},
                other_root: {"src/a.py": "vendor"},
            }
        )

        removal = remove_zone_override(raw, "src/a.py", project_root=current)

        assert removal.removed_project == "generated"
        assert removal.remaining_global is None
        assert current_root not in removal.document["projects"]
        assert removal.document["projects"][other_root] == {"src/a.py": "vendor"}

    def test_clearing_in_one_project_never_deletes_another_project_entry(
        self, projects
    ):
        current, other = projects
        current_root = canonical_project_key(current)
        other_root = canonical_project_key(other)
        raw = _v2(
            {
                current_root: {"src/shared.py": "test"},
                other_root: {"src/shared.py": "vendor"},
            }
        )

        removal = remove_zone_override(raw, "src/shared.py", project_root=current)

        assert removal.document["projects"][other_root] == {
            "src/shared.py": "vendor"
        }
        assert other_root in removal.document["projects"]

    def test_project_scope_with_only_a_global_entry_raises_not_found(
        self, projects
    ):
        current, _other = projects
        raw = _v2({}, {"src/a.py": "vendor"})

        with pytest.raises(ZoneOverrideNotFoundError) as excinfo:
            remove_zone_override(raw, "src/a.py", project_root=current)

        assert "global" in str(excinfo.value)
        assert raw == _v2({}, {"src/a.py": "vendor"}), "nothing was written"

    def test_global_scope_removes_exactly_one_entry_for_every_project(
        self, projects
    ):
        current, _other = projects
        raw = _v2(
            {canonical_project_key(current): {"src/a.py": "generated"}},
            {"src/a.py": "vendor", "src/b.py": "test"},
        )

        removal = remove_zone_override(
            raw, "src/a.py", project_root=current, global_scope=True
        )

        assert removal.removed_project is None
        assert removal.removed_global == "vendor"
        assert removal.remaining_global is None
        assert removal.document["global"] == {"src/b.py": "test"}
        # The project's own shadow is a separate decision and stays.
        assert removal.document["projects"][canonical_project_key(current)] == {
            "src/a.py": "generated"
        }

    def test_global_scope_without_a_global_entry_raises_not_found(self, projects):
        current, _other = projects
        raw = _v2({canonical_project_key(current): {"src/a.py": "generated"}})

        with pytest.raises(ZoneOverrideNotFoundError):
            remove_zone_override(
                raw, "src/a.py", project_root=current, global_scope=True
            )

    def test_removal_is_strict_on_a_malformed_document(self, projects):
        current, _other = projects
        with pytest.raises(ZoneOverrideFormatError):
            remove_zone_override(
                {"version": 3, "global": {}}, "src/a.py", project_root=current
            )

    def test_remove_finds_an_entry_stored_under_an_alias_spelling(self, projects):
        """Storage under ``root/../root`` is still this project's decision."""
        current, _other = projects
        alias = str(current / "nested" / "..")
        raw = _v2({alias: {"src/a.py": "vendor"}})

        removal = remove_zone_override(raw, "src/a.py", project_root=current)

        assert removal.removed_project == "vendor"
        assert removal.document["projects"] == {}

    def test_remove_prefers_the_canonical_value_when_alias_conflicts(
        self, projects
    ):
        current, _other = projects
        root = canonical_project_key(current)
        alias = str(current / "nested" / "..")
        raw = _v2(
            {
                alias: {"src/a.py": "vendor", "src/b.py": "test"},
                root: {"src/a.py": "generated"},
            }
        )

        removal = remove_zone_override(raw, "src/a.py", project_root=current)

        assert removal.removed_project == "generated"
        assert removal.document["projects"] == {root: {"src/b.py": "test"}}

    def test_legacy_entry_can_only_be_removed_with_global_scope(self, projects):
        current, _other = projects
        legacy = {"src/a.py": "vendor"}

        with pytest.raises(ZoneOverrideNotFoundError):
            remove_zone_override(legacy, "src/a.py", project_root=current)

        removal = remove_zone_override(
            legacy, "src/a.py", project_root=current, global_scope=True
        )
        assert removal.removed_global == "vendor"
        assert removal.document == _v2({})

    def test_global_scope_can_remove_a_legacy_path_named_version(
        self, projects
    ):
        """A root file named ``version`` is removable like any global entry."""
        current, _other = projects
        legacy = {"version": "vendor"}

        removal = remove_zone_override(
            legacy, "version", project_root=current, global_scope=True
        )

        assert removal.removed_global == "vendor"
        assert removal.document["global"] == {}
        assert removal.document["projects"] == {}


# ===========================================================================
# adopt
# ===========================================================================


class TestAdoptZoneOverride:
    def test_moves_one_global_entry_into_the_current_project(self, projects):
        current, other = projects
        current_root = canonical_project_key(current)
        other_root = canonical_project_key(other)
        raw = _v2(
            {other_root: {"src/a.py": "vendor"}},
            {"src/a.py": "generated", "src/b.py": "test"},
        )

        document = adopt_zone_override(raw, "src/a.py", project_root=current)

        assert document["global"] == {"src/b.py": "test"}
        assert document["projects"][current_root] == {"src/a.py": "generated"}
        assert document["projects"][other_root] == {"src/a.py": "vendor"}
        view = read_zone_overrides(document, project_root=other)
        assert view.effective == {
            "src/a.py": "vendor",
            "src/b.py": "test",
        }, "the other project keeps its own entry instead of inheriting"
        assert (
            read_zone_overrides(document, project_root=current).effective["src/a.py"]
            == "generated"
        )

    def test_adopting_a_legacy_entry_normalises_the_envelope(self, projects):
        current, _other = projects
        raw = {"src/a.py": "vendor", "src/b.py": "test"}

        document = adopt_zone_override(raw, "src/a.py", project_root=current)

        assert document == _v2(
            {canonical_project_key(current): {"src/a.py": "vendor"}},
            {"src/b.py": "test"},
        )
        assert raw == {"src/a.py": "vendor", "src/b.py": "test"}

    def test_adopting_a_legacy_path_named_version(self, projects):
        """The ``version`` path is adoptable, not mistaken for a marker."""
        current, _other = projects
        raw = {"version": "vendor", "src/a.py": "test"}

        document = adopt_zone_override(raw, "version", project_root=current)

        assert document["projects"] == {
            canonical_project_key(current): {"version": "vendor"}
        }
        assert document["global"] == {"src/a.py": "test"}

    def test_missing_global_entry_raises_not_found(self, projects):
        current, _other = projects
        with pytest.raises(ZoneOverrideNotFoundError):
            adopt_zone_override(_v2({}), "src/a.py", project_root=current)

    def test_existing_project_entry_raises_conflict_even_for_the_same_zone(
        self, projects
    ):
        current, _other = projects
        root = canonical_project_key(current)
        raw = _v2({root: {"src/a.py": "vendor"}}, {"src/a.py": "vendor"})

        with pytest.raises(ZoneOverrideConflictError):
            adopt_zone_override(raw, "src/a.py", project_root=current)

    def test_adopt_is_strict_on_unknown_versions(self, projects):
        current, _other = projects
        with pytest.raises(ZoneOverrideFormatError):
            adopt_zone_override(
                {"version": 9, "global": {"src/a.py": "vendor"}},
                "src/a.py",
                project_root=current,
            )

    def test_adopt_folds_alias_bucket_and_leaves_no_alias_behind(self, projects):
        current, _other = projects
        root = canonical_project_key(current)
        alias = str(current / "nested" / "..")
        raw = _v2({alias: {"src/b.py": "test"}}, {"src/a.py": "vendor"})

        document = adopt_zone_override(raw, "src/a.py", project_root=current)

        assert set(document["projects"]) == {root}
        assert document["projects"][root] == {
            "src/b.py": "test",
            "src/a.py": "vendor",
        }
        assert document["global"] == {}


# ===========================================================================
# empty predicate and view contract
# ===========================================================================


class TestZoneOverridesEmpty:
    @pytest.mark.parametrize(
        "raw",
        [
            None,
            {},
            {"version": 2},
            {"version": 2, "projects": {}, "global": {}},
            {"version": 2, "projects": {"/nowhere": {}}, "global": {}},
        ],
    )
    def test_absent_or_empty_shapes_are_empty(self, projects, raw):
        current, _other = projects
        assert zone_overrides_empty(raw) is True
        assert read_zone_overrides(raw, project_root=current).effective == {}

    @pytest.mark.parametrize(
        "raw",
        [
            {"src/a.py": "vendor"},
            _v2({}, {"src/a.py": "vendor"}),
            {"version": 2, "projects": {"/nowhere": {"src/a.py": "vendor"}}},
            {"version": 3, "global": {"src/a.py": "vendor"}},
            ["not", "a", "mapping"],
        ],
    )
    def test_any_entry_or_malformed_data_is_not_empty(self, projects, raw):
        current, _other = projects
        assert zone_overrides_empty(raw) is False
        _ = current

    def test_versioned_document_is_empty_after_its_last_entry_is_removed(
        self, projects
    ):
        current, _other = projects
        raw = _v2({canonical_project_key(current): {"src/a.py": "vendor"}})
        removal = remove_zone_override(raw, "src/a.py", project_root=current)
        assert zone_overrides_empty(removal.document) is True


class TestViewContract:
    def test_view_is_frozen(self, projects):
        current, _other = projects
        view = read_zone_overrides(None, project_root=current)
        with pytest.raises(FrozenInstanceError):
            view.effective = {}  # type: ignore[misc]
