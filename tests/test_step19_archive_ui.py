"""Step 19: the Archive browsing UI with lazy loading.

The tests run headless with Qt's ``offscreen`` platform, so they work
on a machine with no display.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.media import MediaRepository, MediaService  # noqa: E402
from pam.metadata.merge import MetadataMerger  # noqa: E402
from pam.ui.archive.browser import ArchiveBrowser, Classification  # noqa: E402
from pam.ui.archive.preview_panel import (  # noqa: E402
    BulkActionsPanel,
    PreviewPanel,
    RightPanel,
)
from pam.ui.archive.thumbnail_grid import GridItem, ThumbnailGrid  # noqa: E402
from pam.ui.main_window import MainWindow, SECTIONS  # noqa: E402


@pytest.fixture(scope="session")
def app():
    """One QApplication for the whole session.

    Qt allows only one, and creating a second one is an error.
    """
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture
def browser(app, db, tmp_path, monkeypatch):
    """An Archive browser on an empty database."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    widget = ArchiveBrowser(database=db)
    yield widget
    widget.deleteLater()


def make_media(db, name: str, media_type: str = "image"):
    digest = hashlib.sha256(name.encode()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(f"/tmp/{name}", digest)
    if media_type != media.media_type.value:
        db.connect().execute(
            "UPDATE logical_media SET media_type = ? WHERE media_id = ?",
            (media_type, media.media_id),
        )
        db.connect().commit()
        media = MediaRepository(db.connect()).get(media.media_id)
    return media


class TestGrid:
    def test_the_grid_holds_items(self, app) -> None:
        grid = ThumbnailGrid()
        grid.set_items([GridItem("media-1", "one.jpg")])
        assert grid.item_count() == 1

    def test_setting_items_clears_the_selection(self, app) -> None:
        grid = ThumbnailGrid()
        grid.set_items([GridItem("media-1", "one.jpg")])
        grid.select(["media-1"])
        assert grid.selected_ids() == ["media-1"]

        grid.set_items([GridItem("media-2", "two.jpg")])

        assert grid.selected_ids() == []

    def test_selecting_reports_the_selection(self, app) -> None:
        grid = ThumbnailGrid()
        seen: list[list[str]] = []
        grid.selectionChanged.connect(seen.append)

        grid.set_items([GridItem("media-1", "one.jpg"), GridItem("media-2", "two.jpg")])
        grid.select(["media-1"])

        assert seen[-1] == ["media-1"]

    def test_additive_selection_keeps_the_earlier_items(self, app) -> None:
        grid = ThumbnailGrid()
        grid.set_items([GridItem("media-1", "one.jpg"), GridItem("media-2", "two.jpg")])

        grid.select(["media-1"])
        grid.select(["media-2"], additive=True)

        assert set(grid.selected_ids()) == {"media-1", "media-2"}

    def test_selecting_without_additive_replaces_the_selection(self, app) -> None:
        grid = ThumbnailGrid()
        grid.set_items([GridItem("media-1", "one.jpg"), GridItem("media-2", "two.jpg")])

        grid.select(["media-1"])
        grid.select(["media-2"])

        assert grid.selected_ids() == ["media-2"]

    def test_clearing_the_selection_reports_nothing(self, app) -> None:
        grid = ThumbnailGrid()
        seen: list[list[str]] = []
        grid.selectionChanged.connect(seen.append)
        grid.set_items([GridItem("media-1", "one.jpg")])
        grid.select(["media-1"])

        grid.clear_selection()

        assert seen[-1] == []

    def test_the_selection_is_in_grid_order(self, app) -> None:
        grid = ThumbnailGrid()
        grid.set_items(
            [GridItem("media-1", "a"), GridItem("media-2", "b")]
        )
        grid.select(["media-2", "media-1"])
        assert grid.selected_ids() == ["media-1", "media-2"]


class TestLazyLoading:
    def test_only_the_visible_items_are_reported(self, app) -> None:
        grid = ThumbnailGrid()
        grid.set_items(
            [GridItem(f"media-{i}", f"{i}.jpg") for i in range(500)]
        )
        visible = grid.visible_media_ids()

        assert len(visible) < 500
        assert visible

    def test_the_visible_range_is_reported_when_it_changes(self, app) -> None:
        grid = ThumbnailGrid()
        seen: list[list[str]] = []
        grid.visibleRangeChanged.connect(seen.append)

        grid.set_items([GridItem(f"media-{i}", f"{i}.jpg") for i in range(50)])

        assert seen
        assert seen[-1]

    def test_a_thumbnail_is_set_for_one_item(self, app) -> None:
        grid = ThumbnailGrid()
        grid.set_items([GridItem("media-1", "one.jpg")])
        grid.set_thumbnail("media-1", "/tmp/whatever.webp")
        assert grid.items()[0].thumbnail_path == "/tmp/whatever.webp"

    def test_setting_a_thumbnail_for_an_unknown_item_is_harmless(
        self, app
    ) -> None:
        grid = ThumbnailGrid()
        grid.set_items([GridItem("media-1", "one.jpg")])
        grid.set_thumbnail("no-such-item", "/tmp/whatever.webp")
        assert grid.items()[0].thumbnail_path is None


class TestPreviewPanel:
    def test_the_panel_shows_the_effective_metadata(self, app, db) -> None:
        from pam.metadata.models import ExtractionResult, ExtractorStatus, FieldValue
        from pam.metadata.store import MetadataStore
        from pam.media.models import MediaType
        from pam.metadata.models import ExtractionResult

        media = make_media(db, "photo.jpg")
        store = MetadataStore(db.connect())
        store.store_result(
            media.media_id,
            ExtractionResult(
                path=f"/tmp/photo.jpg",
                extractor="exiftool",
                status=ExtractorStatus.OK,
                media_type=MediaType.IMAGE,
                fields=[
                    FieldValue.from_raw(
                        "Model", "Canon EOS R6", extractor="exiftool"
                    )
                ],
            ),
        )

        panel = PreviewPanel(MetadataMerger(db.connect()))
        panel.show_media(media)

        assert "Canon EOS R6" in panel.field_values()

    def test_a_correction_is_shown_and_marked(self, app, db) -> None:
        from pam.metadata.models import ExtractionResult, ExtractorStatus, FieldValue
        from pam.metadata.store import MetadataStore
        from pam.metadata.overrides import OverrideStore
        from pam.media.models import MediaType
        from pam.metadata.models import ExtractionResult

        media = make_media(db, "photo.jpg")
        store = MetadataStore(db.connect())
        store.store_result(
            media.media_id,
            ExtractionResult(
                path="/tmp/photo.jpg",
                extractor="exiftool",
                status=ExtractorStatus.OK,
                media_type=MediaType.IMAGE,
                fields=[
                    FieldValue.from_raw(
                        "Model", "Canon EOS R6", extractor="exiftool"
                    )
                ],
            ),
        )
        OverrideStore(db.connect()).set_override(
            media.media_id, "Model", "Canon EOS R5"
        )

        panel = PreviewPanel(MetadataMerger(db.connect()))
        panel.show_media(media)

        assert "Canon EOS R5" in panel.field_values()
        assert "Canon EOS R6" not in panel.field_values()
        assert any("corrected" in text for text in panel.row_labels())

    def test_the_panel_is_reused_without_leaking_fields(self, app, db) -> None:
        from pam.metadata.models import ExtractionResult, ExtractorStatus, FieldValue
        from pam.metadata.store import MetadataStore
        from pam.media.models import MediaType
        from pam.metadata.models import ExtractionResult

        first = make_media(db, "first.jpg")
        second = make_media(db, "second.jpg")
        store = MetadataStore(db.connect())
        store.store_result(
            first.media_id,
            ExtractionResult(
                path="/tmp/first.jpg",
                extractor="exiftool",
                status=ExtractorStatus.OK,
                media_type=MediaType.IMAGE,
                fields=[
                    FieldValue.from_raw(
                        "Model", "Canon EOS R6", extractor="exiftool"
                    )
                ],
            ),
        )

        panel = PreviewPanel(MetadataMerger(db.connect()))
        panel.show_media(first)
        before = panel.form.count()

        panel.show_media(second)

        assert panel.form.count() < before + 1
        assert "Canon EOS R6" not in panel.field_values()


class TestRightPanel:
    def test_nothing_selected_hides_the_panel(self, app) -> None:
        panel = RightPanel()
        panel.show_nothing()
        assert panel.mode == "hidden"

    def test_one_selection_shows_the_preview(self, app, db) -> None:
        media = make_media(db, "one.jpg")
        panel = RightPanel()
        panel.show_preview(media)
        assert panel.mode == "preview"

    def test_several_selections_show_the_bulk_panel(self, app) -> None:
        panel = RightPanel()
        panel.show_bulk(["media-1", "media-2"])
        assert panel.mode == "bulk"

    def test_the_preview_is_hidden_when_the_bulk_panel_shows(self, app, db) -> None:
        media = make_media(db, "one.jpg")
        panel = RightPanel()
        panel.show_preview(media)
        panel.show_bulk(["media-1", "media-2"])
        assert not panel.preview.isVisible()

    def test_the_bulk_panel_is_hidden_when_the_preview_shows(self, app, db) -> None:
        media = make_media(db, "one.jpg")
        panel = RightPanel()
        panel.show_bulk(["media-1"])
        panel.show_preview(media)
        assert not panel.bulk.isVisible()

    def test_the_bulk_panel_says_how_many_are_selected(self, app) -> None:
        panel = BulkActionsPanel()
        panel.set_selected(["a", "b", "c"])
        assert "3 items selected" in panel.heading.text()

    def test_one_item_reads_as_one_item(self, app) -> None:
        panel = BulkActionsPanel()
        panel.set_selected(["a"])
        assert "1 item selected" in panel.heading.text()


class TestBrowser:
    def test_the_grid_shows_the_archive(self, app, db, tmp_path) -> None:
        make_media(db, "one.jpg")
        make_media(db, "two.jpg")

        browser = ArchiveBrowser(database=db)
        browser.refresh()

        assert browser.grid.item_count() == 2

    def test_the_images_filter_excludes_videos(self, app, db, tmp_path) -> None:
        make_media(db, "one.jpg", "image")
        make_media(db, "clip.mp4", "video")

        browser = ArchiveBrowser(database=db)
        browser.refresh()
        browser.set_classification(Classification.IMAGE)

        assert browser.grid.item_count() == 1
        assert browser.items()[0].media_type.value == "image"

    def test_the_videos_filter_excludes_images(self, app, db, tmp_path) -> None:
        make_media(db, "one.jpg", "image")
        make_media(db, "clip.mp4", "video")

        browser = ArchiveBrowser(database=db)
        browser.refresh()
        browser.set_classification(Classification.VIDEO)

        assert browser.grid.item_count() == 1
        assert browser.items()[0].media_type.value == "video"

    def test_the_all_filter_shows_everything(self, app, db, tmp_path) -> None:
        make_media(db, "one.jpg", "image")
        make_media(db, "clip.mp4", "video")
        make_media(db, "notes.txt", "unsupported")

        browser = ArchiveBrowser(database=db)
        browser.refresh()
        browser.set_classification(Classification.ALL)

        assert browser.grid.item_count() == 3

    def test_no_selection_hides_the_right_panel(self, app, db, tmp_path) -> None:
        make_media(db, "one.jpg")
        browser = ArchiveBrowser(database=db)
        browser.refresh()

        browser.select([])

        assert browser.right_panel.mode == "hidden"

    def test_one_selection_shows_the_preview(self, app, db, tmp_path) -> None:
        media = make_media(db, "one.jpg")
        browser = ArchiveBrowser(database=db)
        browser.refresh()

        browser.select([media.media_id])

        assert browser.right_panel.mode == "preview"

    def test_several_selections_show_the_bulk_panel(
        self, app, db, tmp_path
    ) -> None:
        first = make_media(db, "one.jpg")
        second = make_media(db, "two.jpg")
        browser = ArchiveBrowser(database=db)
        browser.refresh()

        browser.select([first.media_id, second.media_id])

        assert browser.right_panel.mode == "bulk"

    def test_deselecting_hides_the_panel_again(self, app, db, tmp_path) -> None:
        media = make_media(db, "one.jpg")
        browser = ArchiveBrowser(database=db)
        browser.refresh()

        browser.select([media.media_id])
        assert browser.right_panel.mode == "preview"

        browser.clear_selection()

        assert browser.right_panel.mode == "hidden"

    def test_the_preview_shows_the_item(self, app, db, tmp_path) -> None:
        media = make_media(db, "one.jpg")
        browser = ArchiveBrowser(database=db)
        browser.refresh()

        browser.select([media.media_id])

        assert browser.right_panel.preview.media.media_id == media.media_id

    def test_changing_the_filter_clears_the_selection(
        self, app, db, tmp_path
    ) -> None:
        media = make_media(db, "one.jpg")
        browser = ArchiveBrowser(database=db)
        browser.refresh()
        browser.select([media.media_id])

        browser.set_classification(Classification.VIDEO)

        assert browser.selected_ids() == []
        assert browser.right_panel.mode == "hidden"

    def test_a_deleted_item_is_not_shown(self, app, db, tmp_path) -> None:
        media = make_media(db, "one.jpg")
        db.connect().execute(
            "UPDATE logical_media SET deleted_at = '2024-01-01T00:00:00.000Z' "
            "WHERE media_id = ?",
            (media.media_id,),
        )
        db.connect().commit()

        browser = ArchiveBrowser(database=db)
        browser.refresh()

        assert browser.grid.item_count() == 0

    def test_the_item_count_is_shown(self, app, db, tmp_path) -> None:
        make_media(db, "one.jpg")
        make_media(db, "two.jpg")
        browser = ArchiveBrowser(database=db)
        browser.refresh()
        assert "2 items" in browser.count_label.text()


class TestMainWindow:
    def test_the_sections_are_in_the_agreed_order(self, app) -> None:
        assert SECTIONS == (
            "Archive",
            "Search",
            "Ingestion",
            "Deletion",
            "Catalogue",
            "Storage",
        )

    def test_the_window_opens(self, app, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        window = MainWindow()
        assert window.nav.count() == 6
        window.deleteLater()

    def test_the_archive_section_is_shown_first(self, app, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        window = MainWindow()
        assert window.nav.currentRow() == 0
        window.deleteLater()

    def test_the_unbuilt_sections_are_disabled(self, app, tmp_path, monkeypatch) -> None:
        from PySide6.QtCore import Qt

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        window = MainWindow()

        # Every section has a real implementation now, so every entry
        # is enabled. The test stays as the guard against a section
        # being added to the navigation without being built.
        built = {
            "Archive",
            "Search",
            "Ingestion",
            "Deletion",
            "Catalogue",
            "Storage",
        }
        for row in range(window.nav.count()):
            item = window.nav.item(row)
            enabled = bool(item.flags() & Qt.ItemIsEnabled)
            if window.nav.item(row).text() in built:
                assert enabled
            else:
                assert not enabled
        window.deleteLater()
