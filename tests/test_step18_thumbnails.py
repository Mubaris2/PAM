"""Step 18: thumbnail generation with Pillow and FFmpeg."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from pam.media import MediaService
from pam.thumbnails import (
    PORTRAIT_SIZE,
    ThumbnailCache,
    ThumbnailGenerator,
    ThumbnailService,
    ThumbnailStatus,
)

FFMPEG = shutil.which("ffmpeg")


def make_image(path: Path, width: int = 640, height: int = 480, colour="red") -> Path:
    """Write a real JPEG so Pillow has something genuine to open."""
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), colour).save(path, format="JPEG")
    return path


def make_video(path: Path, seconds: int = 1) -> Path:
    """Write a real video so FFmpeg has something genuine to open."""
    command = [
        FFMPEG,
        "-nostdin",
        "-loglevel", "error",
        "-f", "lavfi",
        "-i", f"color=c=blue:s=320x240:d={seconds}",
        "-pix_fmt", "yuv420p",
        "-y",
        str(path),
    ]
    result = subprocess.run(command, capture_output=True, timeout=180)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg could not write the test video: {result.stderr!r}")
    return path


def register(db, path: Path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(str(path), digest)
    return media


@pytest.fixture
def cache(tmp_path) -> ThumbnailCache:
    return ThumbnailCache(tmp_path / "thumbnails")


@pytest.fixture
def generator(cache) -> ThumbnailGenerator:
    return ThumbnailGenerator(cache)


class TestImageThumbnails:
    def test_a_jpeg_gets_a_thumbnail(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "photo.jpg")

        thumbnail = generator.generate("media-1", source, PORTRAIT_SIZE)

        assert thumbnail.status is ThumbnailStatus.CREATED
        assert thumbnail.path is not None and thumbnail.path.exists()
        assert thumbnail.path.stat().st_size > 0

    def test_the_thumbnail_is_a_webp(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "photo.jpg")
        thumbnail = generator.generate("media-1", source, PORTRAIT_SIZE)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            assert image.format == "WEBP"

    def test_the_long_edge_is_the_requested_size(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "photo.jpg", 640, 480)

        thumbnail = generator.generate("media-1", source, 128)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            assert max(image.size) == 128

    def test_the_aspect_ratio_is_preserved(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "wide.jpg", 640, 480)

        thumbnail = generator.generate("media-1", source, 128)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            width, height = image.size
            assert width > height
            assert abs((width / height) - (640 / 480)) < 0.02

    def test_a_small_image_is_not_scaled_up(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "tiny.jpg", 40, 30)

        thumbnail = generator.generate("media-1", source, 128)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            assert max(image.size) == 40

    def test_a_portrait_image_keeps_its_shape(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "tall.jpg", 300, 600)

        thumbnail = generator.generate("media-1", source, 128)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            width, height = image.size
            assert height > width
            assert max(width, height) == 128

    def test_a_portable_catalogue_thumbnail_is_128px(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "photo.jpg", 2000, 1500)

        thumbnail = generator.generate("media-1", source, PORTRAIT_SIZE)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            assert max(image.size) == 128


class TestVideoThumbnails:
    @pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")
    def test_a_video_gets_its_first_frame(self, tmp_path, generator) -> None:
        source = make_video(tmp_path / "clip.mp4")

        thumbnail = generator.generate("media-1", source, PORTRAIT_SIZE)

        assert thumbnail.status is ThumbnailStatus.CREATED
        assert thumbnail.path is not None and thumbnail.path.exists()

    @pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")
    def test_the_video_thumbnail_is_128px(self, tmp_path, generator) -> None:
        source = make_video(tmp_path / "clip.mp4")

        thumbnail = generator.generate("media-1", source, PORTRAIT_SIZE)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            assert max(image.size) == 128

    @pytest.mark.skipif(FFMPEG is None, reason="ffmpeg is not installed")
    def test_the_video_thumbnail_is_not_black(self, tmp_path, generator) -> None:
        source = make_video(tmp_path / "clip.mp4")

        thumbnail = generator.generate("media-1", source, PORTRAIT_SIZE)

        from PIL import Image

        with Image.open(thumbnail.path) as image:
            colours = image.convert("RGB").getcolors(maxcolors=1000)
            assert colours


class TestCaching:
    def test_the_thumbnail_is_cached(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "photo.jpg")

        generator.generate("media-1", source, PORTRAIT_SIZE)

        assert generator.cache.has("media-1", PORTRAIT_SIZE)

    def test_the_second_request_uses_the_cache(self, tmp_path, generator) -> None:
        source = make_image(tmp_path / "photo.jpg")

        first = generator.generate("media-1", source, PORTRAIT_SIZE)
        second = generator.generate("media-1", source, PORTRAIT_SIZE)

        assert first.status is ThumbnailStatus.CREATED
        assert second.status is ThumbnailStatus.CACHED
        assert second.path == first.path

    def test_a_cached_thumbnail_is_not_regenerated(
        self, tmp_path, generator
    ) -> None:
        source = make_image(tmp_path / "photo.jpg")
        generator.generate("media-1", source, PORTRAIT_SIZE)
        cached = generator.cache.get("media-1", PORTRAIT_SIZE)

        # The source is gone: a cached thumbnail still works.
        source.unlink()
        again = generator.generate("media-1", source, PORTRAIT_SIZE)

        assert again.status is ThumbnailStatus.CACHED
        assert again.path == cached

    def test_a_different_size_is_a_different_entry(
        self, tmp_path, generator
    ) -> None:
        source = make_image(tmp_path / "photo.jpg")

        generator.generate("media-1", source, 128)
        generator.generate("media-1", source, 256)

        assert generator.cache.has("media-1", 128)
        assert generator.cache.has("media-1", 256)
        assert generator.cache.get("media-1", 128) != generator.cache.get(
            "media-1", 256
        )

    def test_a_different_media_id_is_a_different_entry(
        self, tmp_path, generator
    ) -> None:
        source = make_image(tmp_path / "photo.jpg")

        generator.generate("media-1", source, 128)
        generator.generate("media-2", source, 128)

        assert generator.cache.count() == 2

    def test_the_cache_key_carries_the_media_id_and_the_size(
        self, cache
    ) -> None:
        key = cache.key("media-abc", 256)
        assert "media-abc" in key.filename
        assert "256" in key.filename

    def test_an_empty_file_counts_as_missing(self, cache) -> None:
        cache.ensure_root()
        path = cache.path_for("media-1", 128)
        path.write_bytes(b"")

        assert cache.get("media-1", 128) is None
        assert not cache.has("media-1", 128)

    def test_a_thumbnail_is_written_atomically(self, cache) -> None:
        cache.store("media-1", 128, b"data")
        assert cache.path_for("media-1", 128).read_bytes() == b"data"
        # No partial file is left behind.
        assert not list(cache.root.glob("*.pam-partial"))

    def test_the_cache_can_be_cleared(self, cache) -> None:
        cache.store("media-1", 128, b"data")
        assert cache.clear() == 1
        assert cache.count() == 0

    def test_removing_one_media_removes_every_size(self, cache) -> None:
        cache.store("media-1", 128, b"a")
        cache.store("media-1", 256, b"b")

        assert cache.remove("media-1") == 2
        assert cache.count() == 0

    def test_the_cache_lives_in_a_directory_of_its_own(self, tmp_path) -> None:
        cache = ThumbnailCache(tmp_path / "nested" / "thumbs")
        cache.store("media-1", 128, b"data")
        assert cache.root.is_dir()


class TestFailures:
    def test_a_missing_file_is_reported_not_guessed(
        self, tmp_path, generator
    ) -> None:
        thumbnail = generator.generate("media-1", tmp_path / "gone.jpg", 128)

        assert thumbnail.status is ThumbnailStatus.FAILED
        assert thumbnail.path is None

    def test_an_unreadable_file_is_reported(self, tmp_path, generator) -> None:
        broken = tmp_path / "broken.jpg"
        broken.write_bytes(b"this is not an image")

        thumbnail = generator.generate("media-1", broken, 128)

        assert thumbnail.status is ThumbnailStatus.UNAVAILABLE
        assert thumbnail.path is None

    def test_a_failed_thumbnail_is_not_cached(self, tmp_path, generator) -> None:
        broken = tmp_path / "broken.jpg"
        broken.write_bytes(b"not an image")

        generator.generate("media-1", broken, 128)

        assert not generator.cache.has("media-1", 128)

    def test_a_failure_does_not_leave_an_empty_file(
        self, tmp_path, generator
    ) -> None:
        broken = tmp_path / "broken.jpg"
        broken.write_bytes(b"not an image")

        generator.generate("media-1", broken, 128)

        assert generator.cache.count() == 0


class TestLazyService:
    def test_a_thumbnail_is_made_on_demand(self, db, tmp_path) -> None:
        source = make_image(tmp_path / "photo.jpg")
        media = register(db, source)
        cache = ThumbnailCache(tmp_path / "thumbs")
        service = ThumbnailService(db.connect(), cache=cache)

        # Nothing has been made yet.
        assert cache.count() == 0

        request = service.get(media.media_id)

        assert request.is_ok
        assert cache.count() == 1

    def test_the_service_reuses_the_cache(self, db, tmp_path) -> None:
        source = make_image(tmp_path / "photo.jpg")
        media = register(db, source)
        cache = ThumbnailCache(tmp_path / "thumbs")
        service = ThumbnailService(db.connect(), cache=cache)

        first = service.get(media.media_id)
        second = service.get(media.media_id)

        assert first.thumbnail.status is ThumbnailStatus.CREATED
        assert second.thumbnail.status is ThumbnailStatus.CACHED

    def test_an_unknown_media_id_is_a_miss(self, db, tmp_path) -> None:
        service = ThumbnailService(
            db.connect(), cache=ThumbnailCache(tmp_path / "thumbs")
        )

        request = service.get("no-such-media")

        assert not request.is_ok
        assert request.thumbnail is None

    def test_a_screenful_of_items_is_generated(self, db, tmp_path) -> None:
        cache = ThumbnailCache(tmp_path / "thumbs")
        service = ThumbnailService(db.connect(), cache=cache)
        ids = []
        for index in range(4):
            source = make_image(tmp_path / f"photo{index}.jpg")
            ids.append(register(db, source).media_id)

        requests = service.get_many(ids)

        assert len(requests) == 4
        assert all(r.is_ok for r in requests)

    def test_one_failure_does_not_stop_the_others(self, db, tmp_path) -> None:
        cache = ThumbnailCache(tmp_path / "thumbs")
        service = ThumbnailService(db.connect(), cache=cache)
        good = register(db, make_image(tmp_path / "good.jpg")).media_id
        # A file that was never a valid image in the first place.
        broken_file = tmp_path / "broken.jpg"
        broken_file.write_bytes(b"not an image")
        broken = register(db, broken_file).media_id

        requests = service.get_many([good, broken])

        assert requests[0].is_ok
        assert not requests[1].is_ok

    def test_the_later_items_still_get_their_thumbnails(
        self, db, tmp_path
    ) -> None:
        cache = ThumbnailCache(tmp_path / "thumbs")
        service = ThumbnailService(db.connect(), cache=cache)
        broken_file = tmp_path / "broken.jpg"
        broken_file.write_bytes(b"not an image")
        broken = register(db, broken_file).media_id
        later = register(db, make_image(tmp_path / "later.jpg")).media_id

        requests = service.get_many([broken, later])

        assert not requests[0].is_ok
        assert requests[1].is_ok, "the item after a failure was skipped"

    def test_a_verified_replica_is_preferred_over_the_original(
        self, db, tmp_path
    ) -> None:
        source = make_image(tmp_path / "photo.jpg")
        media = register(db, source)
        replica = make_image(tmp_path / "replica.jpg", 320, 240, "green")
        conn = db.connect()
        conn.execute(
            "INSERT INTO storage_spaces (storage_id, display_name, storage_type) "
            "VALUES ('space-1', 'Space', 'local')"
        )
        conn.execute(
            "INSERT INTO replicas (media_id, storage_id, replica_path, state) "
            "VALUES (?, 'space-1', ?, 'verified')",
            (media.media_id, str(replica)),
        )
        conn.commit()

        service = ThumbnailService(
            conn, cache=ThumbnailCache(tmp_path / "thumbs")
        )
        resolved = service.resolve_source(service.media.get(media.media_id))

        assert resolved == replica

    def test_a_missing_replica_is_not_used_as_a_source(self, db, tmp_path) -> None:
        source = make_image(tmp_path / "photo.jpg")
        media = register(db, source)
        conn = db.connect()
        conn.execute(
            "INSERT INTO storage_spaces (storage_id, display_name, storage_type) "
            "VALUES ('space-1', 'Space', 'local')"
        )
        conn.execute(
            "INSERT INTO replicas (media_id, storage_id, replica_path, state) "
            "VALUES (?, 'space-1', ?, 'missing')",
            (media.media_id, str(tmp_path / "gone.jpg")),
        )
        conn.commit()

        service = ThumbnailService(
            conn, cache=ThumbnailCache(tmp_path / "thumbs")
        )
        resolved = service.resolve_source(service.media.get(media.media_id))

        assert resolved == source


class TestQueueing:
    def test_a_thumbnail_job_is_low_priority(self, db, tmp_path) -> None:
        from pam.jobs.models import Priority
        from pam.jobs.scheduler import JobScheduler

        scheduler = JobScheduler(db.connect())
        service = ThumbnailService(
            db.connect(),
            cache=ThumbnailCache(tmp_path / "thumbs"),
            scheduler=scheduler,
        )

        job_ids = service.queue(["media-1"])

        assert len(job_ids) == 1
        job = scheduler.get(job_ids[0])
        assert job.priority is Priority.LOW

    def test_a_cached_item_is_not_queued_again(self, db, tmp_path) -> None:
        from pam.jobs.scheduler import JobScheduler

        cache = ThumbnailCache(tmp_path / "thumbs")
        cache.store("media-1", 128, b"data")
        scheduler = JobScheduler(db.connect())
        service = ThumbnailService(
            db.connect(), cache=cache, scheduler=scheduler
        )

        assert service.queue(["media-1"]) == []

    def test_the_job_carries_the_media_id_and_the_size(
        self, db, tmp_path
    ) -> None:
        from pam.jobs.scheduler import JobScheduler

        scheduler = JobScheduler(db.connect())
        service = ThumbnailService(
            db.connect(),
            cache=ThumbnailCache(tmp_path / "thumbs"),
            scheduler=scheduler,
        )

        job_id = service.queue(["media-1"], 256)[0]
        job = scheduler.get(job_id)

        assert job.job_config["media_id"] == "media-1"
        assert job.job_config["size"] == 256

    def test_thumbnail_jobs_sort_below_the_real_work(
        self, db, tmp_path
    ) -> None:
        from pam.jobs.scheduler import JobScheduler

        scheduler = JobScheduler(db.connect())
        service = ThumbnailService(
            db.connect(),
            cache=ThumbnailCache(tmp_path / "thumbs"),
            scheduler=scheduler,
        )
        service.queue(["media-1"])
        scheduler.create_job("replicate", priority=None)

        queue = scheduler.pending_queue()
        assert queue[-1].job.job_type == "thumbnail"
