"""Step 20: configurable quick search."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.media import MediaService  # noqa: E402
from pam.metadata.models import ExtractionResult, ExtractorStatus, FieldValue  # noqa: E402
from pam.metadata.models import MediaType as MetaMediaType  # noqa: E402
from pam.metadata.store import MetadataStore  # noqa: E402
from pam.search.quick import MatchMode, QuickSearchService  # noqa: E402
from pam.settings.search_fields import (  # noqa: E402
    ALWAYS_SEARCHED,
    DEFAULT_SEARCH_FIELDS,
    SearchFieldSettings,
    SearchFieldStore,
)
from pam.ui.archive.browser import ArchiveBrowser, Classification  # noqa: E402
from pam.ui.archive.quick_search import QuickSearchBar  # noqa: E402


@pytest.fixture(scope="session")
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture
def config_dir(tmp_path, monkeypatch) -> Path:
    """A throwaway config directory."""
    path = tmp_path / "config"
    path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg" / "config"))
    return path


@pytest.fixture
def settings(config_dir) -> SearchFieldSettings:
    return SearchFieldSettings()


def make_media(db, name: str):
    digest = hashlib.sha256(name.encode()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(f"/tmp/{name}", digest)
    return media


def set_metadata(db, media_id: str, field_name: str, value: str) -> None:
    store = MetadataStore(db.connect())
    store.store_result(
        media_id,
        ExtractionResult(
            path=f"/tmp/{media_id}",
            extractor="exiftool",
            status=ExtractorStatus.OK,
            media_type=MetaMediaType.IMAGE,
            fields=[FieldValue.from_raw(field_name, value, extractor="exiftool")],
        ),
    )


# --------------------------------------------------------------------------
# The setting
# --------------------------------------------------------------------------


class TestSearchFieldSettings:
    def test_the_default_fields_are_a_sensible_set(self) -> None:
        fields = SearchFieldSettings().fields()
        assert "original_filename" in fields
        assert "title" in fields

    def test_the_filename_is_always_searched(self) -> None:
        settings = SearchFieldSettings(enabled_fields=["title"])
        settings.set_enabled("original_filename", False)
        assert "original_filename" in settings.fields()

    def test_the_filename_is_not_offered_as_a_toggle(self) -> None:
        settings = SearchFieldSettings()
        settings.set_enabled(ALWAYS_SEARCHED[0], False)
        assert settings.is_enabled(ALWAYS_SEARCHED[0])

    def test_a_field_can_be_turned_on(self) -> None:
        settings = SearchFieldSettings(enabled_fields=[])
        settings.set_enabled("Camera", True)
        assert settings.is_enabled("Camera")

    def test_a_field_can_be_turned_off(self) -> None:
        settings = SearchFieldSettings(enabled_fields=["title"])
        settings.set_enabled("title", False)
        assert not settings.is_enabled("title")

    def test_toggling_twice_does_not_duplicate(self) -> None:
        settings = SearchFieldSettings(enabled_fields=[])
        settings.set_enabled("caption", True)
        settings.set_enabled("caption", True)
        assert settings.fields().count("caption") == 1

    def test_an_empty_name_is_ignored(self) -> None:
        settings = SearchFieldSettings(enabled_fields=["title"])
        settings.set_enabled("   ", True)
        assert settings.fields() == ["original_filename", "title"]

    def test_reset_restores_the_defaults(self) -> None:
        settings = SearchFieldSettings(enabled_fields=["caption"])
        settings.reset_to_defaults()
        assert set(settings.fields()) == set(DEFAULT_SEARCH_FIELDS)

    def test_the_setting_survives_a_round_trip(self) -> None:
        original = SearchFieldSettings(enabled_fields=["title", "model"])
        restored = SearchFieldSettings.from_json(original.to_json())
        assert set(restored.fields()) == set(original.fields())

    def test_an_unreadable_setting_falls_back_to_the_defaults(self) -> None:
        restored = SearchFieldSettings.from_json("not json at all")
        assert set(restored.fields()) == set(DEFAULT_SEARCH_FIELDS)

    def test_an_empty_list_falls_back_to_the_defaults(self) -> None:
        """A setting that searches nothing would look like a broken archive."""
        restored = SearchFieldSettings.from_dict({"enabled_fields": []})
        assert set(restored.fields()) == set(DEFAULT_SEARCH_FIELDS)

    def test_the_setting_is_ordinary_data(self) -> None:
        settings = SearchFieldSettings(enabled_fields=["title"])
        data = settings.to_dict()
        assert "enabled_fields" in data
        assert "title" in data["enabled_fields"]


class TestSearchFieldStore:
    def test_the_default_is_used_when_nothing_is_saved(self, config_dir) -> None:
        store = SearchFieldStore(config_dir)
        assert set(store.load().fields()) == set(DEFAULT_SEARCH_FIELDS)

    def test_a_change_persists_immediately(self, config_dir) -> None:
        store = SearchFieldStore(config_dir)
        settings = store.load()
        settings.set_enabled("caption", True)
        store.save(settings)

        again = SearchFieldStore(config_dir).load()
        assert again.is_enabled("caption")

    def test_the_setting_survives_across_stores(self, config_dir) -> None:
        first = SearchFieldStore(config_dir)
        settings = first.load()
        settings.set_enabled("location", True)
        first.save(settings)

        assert SearchFieldStore(config_dir).load().is_enabled("location")

    def test_the_file_is_json(self, config_dir) -> None:
        store = SearchFieldStore(config_dir)
        settings = store.load()
        settings.set_enabled("caption", True)
        store.save(settings)

        raw = json.loads(store.path().read_text())
        assert "caption" in raw["enabled_fields"]

    def test_the_store_falls_back_when_the_file_is_broken(
        self, config_dir
    ) -> None:
        store = SearchFieldStore(config_dir)
        store.path().write_text("{not json")

        assert set(store.load().fields()) == set(DEFAULT_SEARCH_FIELDS)


# --------------------------------------------------------------------------
# The search
# --------------------------------------------------------------------------


def make_service(db, fields=None) -> QuickSearchService:
    if fields is None:
        fields = ["original_filename", "title", "description", "location"]
    return QuickSearchService(db.connect(), settings=SearchFieldSettings(enabled_fields=fields))


class TestQuickSearch:
    def test_an_empty_search_matches_nothing(self, db) -> None:
        make_media(db, "photo.jpg")
        service = make_service(db)

        assert service.search("").is_empty

    def test_whitespace_is_not_a_search(self, db) -> None:
        make_media(db, "photo.jpg")
        service = make_service(db)

        assert service.search("   ").is_empty

    def test_a_search_matches_the_file_name(self, db) -> None:
        make_media(db, "mumbai-trip.jpg")
        service = make_service(db)

        result = service.search("mumbai")

        assert not result.is_empty
        assert result.count == 1

    def test_the_match_is_case_insensitive(self, db) -> None:
        make_media(db, "mumbai-trip.jpg")
        service = make_service(db)

        assert not service.search("MUMBAI").is_empty

    def test_the_match_is_a_substring(self, db) -> None:
        make_media(db, "mumbai-trip.jpg")
        service = make_service(db)

        assert not service.search("umbai").is_empty

    def test_a_field_the_user_enabled_is_searched(self, db) -> None:
        media = make_media(db, "photo.jpg")
        set_metadata(db, media.media_id, "description", "A quiet street at dawn")
        service = make_service(db, ["original_filename", "description"])

        assert not service.search("street").is_empty

    def test_a_field_the_user_did_not_enable_is_not_searched(self, db) -> None:
        media = make_media(db, "photo.jpg")
        set_metadata(db, media.media_id, "description", "A quiet street at dawn")
        service = make_service(db, ["original_filename"])

        assert service.search("street").is_empty

    def test_every_word_must_match(self, db) -> None:
        make_media(db, "mumbai-street.jpg")
        service = make_service(db)

        assert not service.search("mumbai street").is_empty
        assert service.search("mumbai mountain").is_empty

    def test_any_word_mode_matches_on_one(self, db) -> None:
        make_media(db, "mumbai.jpg")
        service = make_service(db)

        result = service.search("mumbai mountain", MatchMode.ANY)

        assert not result.is_empty

    def test_a_field_the_archive_does_not_have_is_harmless(self, db) -> None:
        make_media(db, "photo.jpg")
        service = make_service(db, ["original_filename", "no_such_field"])

        assert not service.search("photo").is_empty

    def test_the_result_records_what_was_searched(self, db) -> None:
        make_media(db, "photo.jpg")
        service = make_service(db, ["original_filename", "title"])

        result = service.search("photo")

        assert "original_filename" in result.fields
        assert "title" in result.fields

    def test_the_result_records_the_query(self, db) -> None:
        make_media(db, "photo.jpg")
        service = make_service(db)

        assert service.search("photo").query == "photo"

    def test_a_correction_is_searched_not_the_raw_base(self, db) -> None:
        """The user corrected the value, so the corrected value must match."""
        from pam.metadata.overrides import OverrideStore

        media = make_media(db, "photo.jpg")
        set_metadata(db, media.media_id, "description", "Mumbai")
        OverrideStore(db.connect()).set_override(
            media.media_id, "description", "Delhi"
        )
        service = make_service(db, ["original_filename", "description"])

        assert not service.search("delhi").is_empty
        assert service.search("mumbai").is_empty

    def test_tags_are_searched(self, db) -> None:
        from pam.tags import TagRepository

        media = make_media(db, "photo.jpg")
        tags = TagRepository(db.connect())
        tag = tags.create("holiday")
        tags.assign(media.media_id, tag.tag_id)
        service = make_service(db, ["original_filename"])

        assert not service.search("holiday").is_empty

    def test_a_deleted_item_never_matches(self, db) -> None:
        make_media(db, "photo.jpg")
        db.connect().execute(
            "UPDATE logical_media SET deleted_at = '2024-01-01T00:00:00.000Z' "
            "WHERE media_id = (SELECT media_id FROM logical_media LIMIT 1)"
        )
        db.connect().commit()
        service = make_service(db)

        assert service.search("photo").is_empty

    def test_the_matching_items_can_be_fetched(self, db) -> None:
        media = make_media(db, "mumbai.jpg")
        service = make_service(db)

        items = service.search_media("mumbai")

        assert [i.media_id for i in items] == [media.media_id]

    def test_the_count_is_available_before_fetching(self, db) -> None:
        make_media(db, "mumbai.jpg")
        service = make_service(db)

        assert service.count("mumbai") == 1

    def test_search_is_general_not_image_specific(self, db) -> None:
        """Quick search is text-oriented, so a video matches too."""
        media = make_media(db, "holiday-clip.mp4")
        db.connect().execute(
            "UPDATE logical_media SET media_type = 'video' WHERE media_id = ?",
            (media.media_id,),
        )
        db.connect().commit()
        service = make_service(db)

        assert not service.search("holiday").is_empty

    def test_the_available_fields_come_from_the_archive(self, db) -> None:
        media = make_media(db, "photo.jpg")
        set_metadata(db, media.media_id, "CustomField", "whatever")
        service = make_service(db)

        assert "CustomField" in service.available_fields()

    def test_the_available_fields_include_the_defaults(self, db) -> None:
        make_media(db, "photo.jpg")
        service = make_service(db)

        for name in DEFAULT_SEARCH_FIELDS:
            assert name in service.available_fields()


# --------------------------------------------------------------------------
# The UI
# --------------------------------------------------------------------------


class TestQuickSearchBar:
    def test_the_bar_starts_empty(self, app, db) -> None:
        service = make_service(db)
        bar = QuickSearchBar(service)

        assert bar.text() == ""

    def test_typing_filters_the_grid(self, app, db, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "mumbai.jpg")
        make_media(db, "delhi.jpg")
        service = make_service(db)
        browser = ArchiveBrowser(database=db, search_service=service)
        browser.refresh()

        browser.search_bar.set_text("mumbai")
        browser.search_bar.run_search()

        assert browser.grid.item_count() == 1
        assert browser.items()[0].original_filename == "mumbai.jpg"

    def test_clearing_restores_the_whole_archive(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "mumbai.jpg")
        make_media(db, "delhi.jpg")
        service = make_service(db)
        browser = ArchiveBrowser(database=db, search_service=service)
        browser.refresh()

        browser.search_bar.set_text("mumbai")
        browser.search_bar.run_search()
        browser.search_bar.clear()

        assert browser.grid.item_count() == 2

    def test_a_search_with_no_matches_shows_nothing(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "mumbai.jpg")
        service = make_service(db)
        browser = ArchiveBrowser(database=db, search_service=service)
        browser.refresh()

        browser.search_bar.set_text("nothing-matches-this")
        browser.search_bar.run_search()

        assert browser.grid.item_count() == 0

    def test_the_search_and_the_classification_filter_combine(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        video = make_media(db, "holiday-clip.mp4")
        image = make_media(db, "holiday-photo.jpg")
        db.connect().execute(
            "UPDATE logical_media SET media_type = 'video' WHERE media_id = ?",
            (video.media_id,),
        )
        db.connect().commit()
        service = make_service(db)
        browser = ArchiveBrowser(database=db, search_service=service)
        browser.refresh()

        browser.search_bar.set_text("holiday")
        browser.search_bar.run_search()
        browser.set_classification(Classification.VIDEO)

        assert browser.grid.item_count() == 1
        assert browser.items()[0].media_id == video.media_id

    def test_a_changed_field_setting_takes_effect(
        self, app, db, tmp_path, monkeypatch, config_dir
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        media = make_media(db, "photo.jpg")
        set_metadata(db, media.media_id, "description", "A quiet street at dawn")
        store = SearchFieldStore(config_dir)
        service = make_service(db, ["original_filename"])
        browser = ArchiveBrowser(database=db, search_service=service, search_store=store)
        browser.refresh()

        browser.search_bar.set_text("street")
        browser.search_bar.run_search()
        assert browser.grid.item_count() == 0

        # The user turns on "description" and searches again.
        browser._on_search_fields_changed(
            SearchFieldSettings(enabled_fields=["original_filename", "description"])
        )
        browser.search_bar.set_text("street")
        browser.search_bar.run_search()

        assert browser.grid.item_count() == 1

    def test_the_count_is_shown_next_to_the_box(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "mumbai.jpg")
        service = make_service(db)
        browser = ArchiveBrowser(database=db, search_service=service)
        browser.refresh()

        browser.search_bar.set_text("mumbai")
        browser.search_bar.run_search()

        assert "1 result" in browser.search_bar.count_label.text()

    def test_refresh_keeps_the_active_search(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        """A refresh after ingesting must not silently drop the filter."""
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "mumbai.jpg")
        make_media(db, "delhi.jpg")
        service = make_service(db)
        browser = ArchiveBrowser(database=db, search_service=service)
        browser.refresh()

        browser.search_bar.set_text("mumbai")
        browser.search_bar.run_search()
        browser.refresh()

        assert browser.grid.item_count() == 1

    def test_the_search_survives_a_migration(
        self, db, tmp_path, monkeypatch, config_dir
    ) -> None:
        """The setting is not in the database, so a rebuild keeps it."""
        store = SearchFieldStore(config_dir)
        settings = store.load()
        settings.set_enabled("caption", True)
        store.save(settings)

        other = SearchFieldStore(config_dir).load()
        assert other.is_enabled("caption")


class TestMode:
    def test_the_mode_can_be_changed(self, app, db) -> None:
        service = make_service(db)
        bar = QuickSearchBar(service)

        bar.set_mode(MatchMode.ANY)

        assert bar.mode is MatchMode.ANY

    def test_the_mode_is_used_by_the_search(
        self, app, db, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        make_media(db, "mumbai.jpg")
        service = make_service(db)
        browser = ArchiveBrowser(database=db, search_service=service)
        browser.refresh()

        browser.search_bar.set_mode(MatchMode.ANY)
        browser.search_bar.set_text("mumbai nomatch")
        browser.search_bar.run_search()

        assert browser.grid.item_count() == 1