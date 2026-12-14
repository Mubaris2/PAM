"""Step 30: catalogue generation and the Catalogue section."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.catalogue import (  # noqa: E402
    CatalogueGenerator,
    CatalogueStatus,
)
from pam.catalogue.generator import read_catalogue  # noqa: E402
from pam.db.schema import Database  # noqa: E402
from pam.jobs.models import JobState, Priority  # noqa: E402
from pam.media import MediaService  # noqa: E402
from pam.ui.catalogue.filter_view import (  # noqa: E402
    CatalogueClassification,
    CatalogueFilterView,
)
from pam.ui.catalogue.panel import CataloguePanel  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "pam.db")
    database.connect()
    database.migrate()
    yield database
    database.close()


@pytest.fixture()
def cache_dir(tmp_path) -> Path:
    directory = tmp_path / "thumbnails"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@pytest.fixture()
def generator(db, cache_dir) -> CatalogueGenerator:
    return CatalogueGenerator(db.connect(), cache_dir=cache_dir)


def make_image(path: Path, width: int = 640, height: int = 480, colour="red") -> Path:
    """Write a real JPEG so Pillow has something genuine to open."""
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), colour).save(path, format="JPEG")
    return path


def register(db, path: Path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(str(path), digest)
    return media


@pytest.fixture()
def two_images(db, tmp_path):
    first = make_image(tmp_path / "one.jpg", colour="red")
    second = make_image(tmp_path / "two.jpg", colour="blue")
    return register(db, first), register(db, second)


# -- the generator ---------------------------------------------------------


def test_the_catalogue_is_written(db, generator, two_images, tmp_path):
    media, _other = two_images

    report = generator.generate([media.media_id], tmp_path / "out")

    assert report.root.exists()
    assert (report.root / "catalogue.json").exists()


def test_the_index_holds_the_item(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert len(payload["items"]) == 1
    assert payload["items"][0]["media_id"] == media.media_id


def test_the_index_records_the_filename(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert payload["items"][0]["filename"] == "one.jpg"


def test_the_index_records_the_content_hash(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert payload["items"][0]["content_hash"] == media.content_hash


def test_the_index_records_the_metadata(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert "metadata" in payload["items"][0]


def test_the_effective_metadata_is_written(db, generator, two_images, tmp_path):
    """A corrected field is the field the user believes."""
    from pam.metadata.overrides import OverrideStore

    media, _other = two_images
    OverrideStore(db.connect()).set_override(
        media.media_id, "creation_time", "2020-01-02T03:04:05Z"
    )

    generator.generate([media.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert (
        payload["items"][0]["metadata"]["creation_time"]
        == "2020-01-02T03:04:05Z"
    )


def test_a_thumbnail_is_written(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    thumbnails = list((tmp_path / "out" / "thumbnails").glob("*.webp"))
    assert len(thumbnails) == 1


def test_the_thumbnail_is_128_pixels(db, generator, two_images, tmp_path):
    from PIL import Image

    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    thumbnail = next((tmp_path / "out" / "thumbnails").glob("*.webp"))
    with Image.open(thumbnail) as image:
        assert max(image.size) <= 128


def test_the_thumbnail_is_a_webp(db, generator, two_images, tmp_path):
    from PIL import Image

    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    thumbnail = next((tmp_path / "out" / "thumbnails").glob("*.webp"))
    with Image.open(thumbnail) as image:
        assert image.format == "WEBP"


def test_the_thumbnail_is_named_by_the_media_id(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    thumbnail = next((tmp_path / "out" / "thumbnails").glob("*.webp"))
    assert thumbnail.stem == media.media_id


def test_the_index_points_at_the_thumbnail(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    thumbnail = payload["items"][0]["thumbnail"]
    assert thumbnail == f"thumbnails/{media.media_id}.webp"
    assert (tmp_path / "out" / thumbnail).exists()


def test_the_original_media_is_not_included(db, generator, two_images, tmp_path):
    """A catalogue is a representation, never a copy of the originals."""
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    for path in (tmp_path / "out").rglob("*"):
        if path.is_file():
            assert path.suffix.lower() != ".jpg"


def test_only_the_asked_for_items_are_included(db, generator, two_images, tmp_path):
    first, second = two_images

    generator.generate([first.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert [item["media_id"] for item in payload["items"]] == [first.media_id]


def test_two_items_both_appear(db, generator, two_images, tmp_path):
    first, second = two_images

    generator.generate([first.media_id, second.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert len(payload["items"]) == 2


def test_an_item_with_no_thumbnail_is_still_included(
    db, generator, two_images, tmp_path
):
    media, _other = two_images
    # The source file is gone, so no thumbnail can be made.
    Path(media.original_source_path).unlink()

    report = generator.generate([media.media_id], tmp_path / "out")

    assert report.results[0].status is CatalogueStatus.THUMBNAIL_MISSING
    payload = read_catalogue(tmp_path / "out")
    assert len(payload["items"]) == 1


def test_a_missing_thumbnail_is_reported(db, generator, two_images, tmp_path):
    media, _other = two_images
    Path(media.original_source_path).unlink()

    report = generator.generate([media.media_id], tmp_path / "out")

    assert report.results[0].detail


def test_no_empty_thumbnail_is_written(db, generator, two_images, tmp_path):
    media, _other = two_images
    Path(media.original_source_path).unlink()

    generator.generate([media.media_id], tmp_path / "out")

    thumbnails = list((tmp_path / "out" / "thumbnails").glob("*.webp"))
    assert not thumbnails


def test_an_item_that_is_gone_is_reported_as_failed(
    db, generator, two_images, tmp_path
):
    report = generator.generate(["media-does-not-exist"], tmp_path / "out")

    assert report.results[0].status is CatalogueStatus.FAILED


def test_the_catalogue_has_a_format_version(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    payload = read_catalogue(tmp_path / "out")
    assert payload["version"] == 1


def test_the_index_is_valid_json(db, generator, two_images, tmp_path):
    media, _other = two_images

    generator.generate([media.media_id], tmp_path / "out")

    text = (tmp_path / "out" / "catalogue.json").read_text()
    assert json.loads(text)


# -- the job ----------------------------------------------------------------


def test_the_generation_is_tracked_as_a_job(db, generator, two_images, tmp_path):
    media, _other = two_images

    report = generator.generate([media.media_id], tmp_path / "out")

    assert report.job_id is not None


def test_the_job_is_normal_priority(db, generator, two_images, tmp_path):
    media, _other = two_images

    report = generator.generate([media.media_id], tmp_path / "out")

    job = generator.scheduler.get(report.job_id)
    assert job.priority is Priority.NORMAL


def test_the_job_succeeds(db, generator, two_images, tmp_path):
    media, _other = two_images

    report = generator.generate([media.media_id], tmp_path / "out")

    job = generator.scheduler.get(report.job_id)
    assert job.state is JobState.SUCCEEDED


def test_the_job_records_the_output(db, generator, two_images, tmp_path):
    media, _other = two_images

    report = generator.generate([media.media_id], tmp_path / "out")

    job = generator.scheduler.get(report.job_id)
    assert job.job_config["output"] == str(report.root)


def test_the_job_progress_reaches_the_total(db, generator, two_images, tmp_path):
    first, second = two_images

    report = generator.generate([first.media_id, second.media_id], tmp_path / "out")

    job = generator.scheduler.get(report.job_id)
    assert job.progress.current == 2
    assert job.progress.total == 2


# -- the filter view --------------------------------------------------------


def test_the_filter_view_shows_everything_by_default(db, two_images):
    view = CatalogueFilterView(database=db)
    view.refresh()

    assert len(view.media_ids()) == 2


def test_the_filter_view_can_show_only_images(db, tmp_path):
    image = make_image(tmp_path / "a.jpg")
    media = register(db, image)

    view = CatalogueFilterView(database=db)
    view.refresh()
    view.set_classification(CatalogueClassification.IMAGE)

    assert view.media_ids() == [media.media_id]


def test_the_filter_view_reports_the_change(db, two_images):
    view = CatalogueFilterView(database=db)

    seen: list[list[str]] = []
    view.filterChanged.connect(lambda ids: seen.append(list(ids)))
    view.refresh()

    assert seen


def test_the_quick_search_narrows_the_list(db, two_images):
    view = CatalogueFilterView(database=db)
    view.refresh()

    view.run_search("one.jpg")
    view.search_bar.run_search()

    assert len(view.media_ids()) == 1


def test_clearing_the_search_restores_everything(db, two_images):
    view = CatalogueFilterView(database=db)
    view.refresh()
    view.run_search("one.jpg")
    view.search_bar.run_search()

    view.clear_search()

    assert len(view.media_ids()) == 2


# -- the panel --------------------------------------------------------------


def test_the_panel_shows_the_selected_count(db, two_images):
    panel = CataloguePanel(database=db)
    panel.filter_view.refresh()

    assert "2 items selected" in panel.summary.text()


def test_the_panel_generates_a_catalogue(db, two_images, tmp_path):
    panel = CataloguePanel(database=db)
    panel.filter_view.refresh()
    panel.output_edit.setText(str(tmp_path / "out"))

    report = panel.generate()

    assert report is not None
    assert (tmp_path / "out" / "catalogue" / "catalogue.json").exists()


def test_the_panel_reports_the_results(db, two_images, tmp_path):
    panel = CataloguePanel(database=db)
    panel.filter_view.refresh()
    panel.output_edit.setText(str(tmp_path / "out"))

    panel.generate()

    assert len(panel.results()) == 2
    assert panel.results()[0][1] == "included"


def test_the_panel_shows_the_job(db, two_images, tmp_path):
    panel = CataloguePanel(database=db)
    panel.filter_view.refresh()
    panel.output_edit.setText(str(tmp_path / "out"))

    panel.generate()

    assert "normal" in panel.job_label.text()


def test_nothing_is_written_when_nothing_is_selected(db, tmp_path):
    panel = CataloguePanel(database=db)
    panel.output_edit.setText(str(tmp_path / "out"))

    report = panel.generate()

    assert report is None
    assert not (tmp_path / "out" / "catalogue").exists()


def test_nothing_is_written_without_an_output_path(db, two_images):
    panel = CataloguePanel(database=db)
    panel.filter_view.refresh()
    panel.output_edit.setText("")

    report = panel.generate()

    assert report is None


def test_the_catalogue_section_is_enabled(db):
    from pam.ui.main_window import READY_SECTIONS, SECTIONS

    assert "Catalogue" in SECTIONS
    assert "Catalogue" in READY_SECTIONS
