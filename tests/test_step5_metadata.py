"""Step 5: metadata extraction with ExifTool and FFprobe."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from pam.media import MediaService, hash_file
from pam.media.models import MediaType
from pam.metadata import (
    ExtractorRegistry,
    ExtractorStatus,
    ExifToolExtractor,
    FFprobeExtractor,
    MetadataStore,
    classify_value,
    normalise_datetime,
)
from pam.metadata.extractors.exiftool import ExifToolError
from pam.metadata.extractors.ffprobe import FFprobeError
from pam.metadata.models import ExtractionResult, FieldValue
from pam.metadata.registry import default_extractors

FFPROBE = shutil.which("ffprobe")
FFMPEG = shutil.which("ffmpeg")
EXIFTOOL = shutil.which("exiftool")


@pytest.fixture
def store(db) -> MetadataStore:
    return MetadataStore(db.connect())


@pytest.fixture
def media_id(db, tmp_path: Path) -> str:
    """A registered logical media item with a real file behind it."""
    source = tmp_path / "source.jpg"
    source.write_bytes(b"pretend-jpeg-bytes")
    digest = hash_file(source).content_hash
    media, _ = MediaService(db.connect()).register_file(source, digest)
    return media.media_id


@pytest.fixture
def sample_mp4(tmp_path: Path) -> Path:
    """A real MP4 made with FFmpeg, or skip when FFmpeg is missing."""
    if FFMPEG is None:
        pytest.skip("ffmpeg is not installed")
    target = tmp_path / "sample.mp4"
    completed = subprocess.run(
        [
            FFMPEG, "-v", "quiet", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=5",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0 or not target.exists():
        pytest.skip("could not build a sample MP4 with ffmpeg")
    return target


class TestValueClassification:
    def test_plain_text_stays_text(self) -> None:
        assert classify_value("exif:lensmodel", "50mm f/1.8") == "text"

    def test_width_is_numeric(self) -> None:
        assert classify_value("width", "1920") == "number"

    def test_duration_is_numeric(self) -> None:
        assert classify_value("duration_seconds", "12.5") == "number"

    def test_datetime_key_is_a_datetime(self) -> None:
        assert classify_value("exif:datetimeoriginal", "2024:05:01 12:30:00") == "datetime"

    def test_non_numeric_value_stays_text(self) -> None:
        """A width that is not a number must not be stored as one."""
        assert classify_value("width", "unknown") == "text"

    def test_field_value_from_raw_keeps_type(self) -> None:
        field = FieldValue.from_raw("width", 1920, extractor="ffprobe")
        assert field.value == "1920"
        assert field.value_type == "number"

    def test_field_value_from_raw_handles_none(self) -> None:
        field = FieldValue.from_raw("x", None)
        assert field.value == ""
        assert field.is_empty

    def test_field_value_from_raw_flattens_float(self) -> None:
        field = FieldValue.from_raw("width", 1920.0)
        assert field.value == "1920"


class TestDatetimeNormalisation:
    def test_exif_style_date_is_kept_as_utc(self) -> None:
        assert normalise_datetime("2024:05:01 12:30:00") == "2024-05-01T12:30:00Z"

    def test_iso_with_z(self) -> None:
        assert normalise_datetime("2024-05-01T12:30:00Z") == "2024-05-01T12:30:00Z"

    def test_offset_is_converted_to_utc(self) -> None:
        assert normalise_datetime("2024-05-01T18:00:00+05:30") == "2024-05-01T12:30:00Z"

    def test_unparsable_value_is_returned_unchanged(self) -> None:
        """Never invent a timestamp that the tool did not report."""
        assert normalise_datetime("not a date") == "not a date"

    def test_empty_value_is_none(self) -> None:
        assert normalise_datetime("") is None


class TestExifToolWrapper:
    def test_availability_is_reported(self) -> None:
        extractor = ExifToolExtractor()
        assert extractor.is_available() == (EXIFTOOL is not None)

    def test_info_reports_missing_tool(self) -> None:
        extractor = ExifToolExtractor(executable="definitely-not-a-real-tool")
        info = extractor.info()
        assert not info.available
        assert info.name == "exiftool"
        assert "not found" in (info.detail or "")

    def test_info_reports_presence(self) -> None:
        info = ExifToolExtractor().info()
        assert info.name == "exiftool"
        assert info.supports_images
        assert not info.supports_videos

    def test_missing_tool_returns_unavailable_not_crash(self) -> None:
        extractor = ExifToolExtractor(executable="definitely-not-a-real-tool")
        result = extractor.extract("/tmp/nothing.jpg")
        assert result.status is ExtractorStatus.UNAVAILABLE
        assert result.detail

    def test_missing_file_returns_failed(self) -> None:
        result = ExifToolExtractor().extract("/tmp/definitely-missing-file.jpg")
        assert result.status in (ExtractorStatus.FAILED, ExtractorStatus.UNAVAILABLE)

    def test_extraction_parses_json(self, monkeypatch, tmp_path: Path) -> None:
        """The JSON shape ExifTool produces is parsed into flat fields."""
        extractor = ExifToolExtractor(executable="fake-exiftool")
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/fake-exiftool")
        target = tmp_path / "a.jpg"
        target.write_bytes(b"jpeg")

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(
                command,
                0,
                stdout='[{"SourceFile": "a.jpg", "EXIF:DateTimeOriginal": '
                       '"2024:05:01 12:30:00", "EXIF:ImageWidth": 1920}]',
                stderr="",
            )

        monkeypatch.setattr(subprocess, "run", fake_run)
        result = extractor.extract(target)
        assert result.is_ok
        names = {f.field_name for f in result.fields}
        assert "EXIF:DateTimeOriginal" in names
        assert "SourceFile" not in names

    def test_tool_failure_is_reported(self, monkeypatch, tmp_path: Path) -> None:
        extractor = ExifToolExtractor(executable="fake-exiftool")
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/fake-exiftool")
        target = tmp_path / "a.jpg"
        target.write_bytes(b"jpeg")

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="boom")

        monkeypatch.setattr(subprocess, "run", fake_run)
        result = extractor.extract(target)
        assert result.status is ExtractorStatus.FAILED
        assert "boom" in (result.detail or "")

    def test_unparsable_output_is_reported(self, monkeypatch, tmp_path: Path) -> None:
        extractor = ExifToolExtractor(executable="fake-exiftool")
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/fake-exiftool")
        target = tmp_path / "a.jpg"
        target.write_bytes(b"jpeg")

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(command, 0, stdout="not json", stderr="")

        monkeypatch.setattr(subprocess, "run", fake_run)
        result = extractor.extract(target)
        assert result.status is ExtractorStatus.FAILED


class TestFFprobeWrapper:
    def test_availability_is_reported(self) -> None:
        extractor = FFprobeExtractor()
        assert extractor.is_available() == (FFPROBE is not None)

    def test_missing_tool_returns_unavailable_not_crash(self) -> None:
        extractor = FFprobeExtractor(executable="definitely-not-a-real-tool")
        result = extractor.extract("/tmp/nothing.mp4")
        assert result.status is ExtractorStatus.UNAVAILABLE
        assert result.detail

    def test_info_reports_missing_tool(self) -> None:
        info = FFprobeExtractor(executable="definitely-not-a-real-tool").info()
        assert not info.available
        assert "not found" in (info.detail or "")

    def test_tool_failure_is_reported(self, monkeypatch, tmp_path: Path) -> None:
        extractor = FFprobeExtractor(executable="fake-ffprobe")
        monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/fake-ffprobe")
        target = tmp_path / "a.mp4"
        target.write_bytes(b"video")

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="bad file")

        monkeypatch.setattr(subprocess, "run", fake_run)
        result = extractor.extract(target)
        assert result.status is ExtractorStatus.FAILED
        assert "bad file" in (result.detail or "")

    @pytest.mark.skipif(FFPROBE is None, reason="ffprobe is not installed")
    def test_real_mp4_gives_duration_codec_and_resolution(self, sample_mp4: Path) -> None:
        """The full pipeline on a real MP4 built by FFmpeg."""
        result = FFprobeExtractor().extract(sample_mp4)
        assert result.is_ok
        values = result.as_dict()
        assert "duration_seconds" in values
        assert float(values["duration_seconds"]) > 0
        assert values["codec"] == "h264"
        assert values["width"] == "160"
        assert values["height"] == "120"

    @pytest.mark.skipif(FFPROBE is None, reason="ffprobe is not installed")
    def test_real_mp4_gives_a_duration_in_seconds(self, sample_mp4: Path) -> None:
        """Duration must come out as a number, not a fraction or a string."""
        result = FFprobeExtractor().extract(sample_mp4)
        field = next(f for f in result.fields if f.field_name == "duration_seconds")
        assert field.value_type == "number"
        assert field.number > 0

    @pytest.mark.skipif(FFPROBE is None, reason="ffprobe is not installed")
    def test_real_mp4_resolution_is_numeric(self, sample_mp4: Path) -> None:
        result = FFprobeExtractor().extract(sample_mp4)
        width = next(f for f in result.fields if f.field_name == "width")
        assert width.value_type == "number"
        assert width.number == 160


class TestRegistry:
    def test_default_extractors_are_registered(self) -> None:
        registry = ExtractorRegistry()
        assert "exiftool" in registry.names
        assert "ffprobe" in registry.names

    def test_report_lists_every_extractor(self) -> None:
        report = ExtractorRegistry().report()
        assert len(report.entries) == 2
        assert {e.name for e in report.entries} == {"exiftool", "ffprobe"}

    def test_missing_extractors_are_reported(self) -> None:
        registry = ExtractorRegistry(
            [ExifToolExtractor(executable="nope-tool"), FFprobeExtractor()]
        )
        assert "exiftool" in registry.missing()

    def test_available_extractors_are_reported(self) -> None:
        registry = ExtractorRegistry(
            [ExifToolExtractor(executable="nope-tool"), FFprobeExtractor()]
        )
        assert "ffprobe" in registry.available()

    def test_extractor_can_be_disabled(self) -> None:
        registry = ExtractorRegistry()
        assert registry.disable("ffprobe")
        assert not registry.is_enabled("ffprobe")

    def test_extractor_can_be_re_enabled(self) -> None:
        registry = ExtractorRegistry()
        registry.disable("ffprobe")
        assert registry.enable("ffprobe")
        assert registry.is_enabled("ffprobe")

    def test_disabling_twice_reports_no_change(self) -> None:
        registry = ExtractorRegistry()
        registry.disable("ffprobe")
        assert not registry.disable("ffprobe")

    def test_enabling_twice_reports_no_change(self) -> None:
        registry = ExtractorRegistry()
        assert not registry.enable("ffprobe")

    def test_unknown_extractor_cannot_be_enabled(self) -> None:
        registry = ExtractorRegistry()
        assert not registry.enable("nope")
        assert not registry.is_enabled("nope")

    def test_set_enabled_works(self) -> None:
        registry = ExtractorRegistry()
        registry.set_enabled("ffprobe", False)
        assert not registry.is_enabled("ffprobe")
        registry.set_enabled("ffprobe", True)
        assert registry.is_enabled("ffprobe")

    def test_image_routes_to_exiftool_only(self) -> None:
        registry = ExtractorRegistry()
        chosen = registry.extractors_for(MediaType.IMAGE)
        assert [e.name for e in chosen] == ["exiftool"]

    def test_video_routes_to_ffprobe_only(self) -> None:
        registry = ExtractorRegistry()
        chosen = registry.extractors_for(MediaType.VIDEO)
        assert [e.name for e in chosen] == ["ffprobe"]

    def test_unsupported_type_routes_to_nothing(self) -> None:
        registry = ExtractorRegistry()
        assert registry.extractors_for(MediaType.UNSUPPORTED) == []

    def test_disabled_extractor_is_not_used(self) -> None:
        registry = ExtractorRegistry()
        registry.disable("ffprobe")
        assert registry.extractors_for(MediaType.VIDEO) == []

    def test_extract_on_unsupported_file_is_skipped(self, tmp_path: Path) -> None:
        target = tmp_path / "notes.txt"
        target.write_text("hello")
        results = ExtractorRegistry().extract(target)
        assert len(results) == 1
        assert results[0].status is ExtractorStatus.SKIPPED

    def test_extract_reports_one_result_per_extractor(self, tmp_path: Path) -> None:
        target = tmp_path / "clip.mp4"
        target.write_bytes(b"not really a video")
        results = ExtractorRegistry().extract(target, media_type=MediaType.VIDEO)
        assert len(results) == 1
        assert results[0].extractor == "ffprobe"

    def test_missing_extractor_does_not_stop_the_others(self, tmp_path: Path) -> None:
        registry = ExtractorRegistry(
            [ExifToolExtractor(executable="nope-tool"), FFprobeExtractor()]
        )
        target = tmp_path / "clip.mp4"
        target.write_bytes(b"not really a video")
        results = registry.extract(target, media_type=MediaType.VIDEO)
        # ffprobe is the only video extractor, so it must still have run.
        assert any(r.extractor == "ffprobe" for r in results)

    def test_custom_extractor_can_be_registered(self) -> None:
        class Dummy:
            name = "dummy"
            enabled = True
            media_types = (MediaType.IMAGE,)

            def info(self):
                from pam.metadata.models import ExtractorInfo

                return ExtractorInfo(
                    name="dummy", executable="dummy", description="d",
                    media_types=(MediaType.IMAGE,), available=True,
                )

            def extract(self, path):
                return ExtractionResult(
                    path=str(path), extractor="dummy",
                    status=ExtractorStatus.OK, media_type=MediaType.IMAGE,
                    fields=[FieldValue.from_raw("dummy_field", "1", "dummy")],
                )

        registry = ExtractorRegistry([Dummy()])
        assert "dummy" in registry.names
        results = registry.extract("/tmp/x.jpg", media_type=MediaType.IMAGE)
        assert results[0].is_ok
        assert results[0].as_dict()["dummy_field"] == "1"


class TestMetadataStore:
    def test_field_is_stored(self, store: MetadataStore, media_id: str) -> None:
        store.store_field(media_id, "width", "1920", "number", "ffprobe")
        assert store.get_field(media_id, "width").field_value == "1920"

    def test_fields_are_listed(self, store: MetadataStore, media_id: str) -> None:
        store.store_field(media_id, "width", "1920", "number", "ffprobe")
        store.store_field(media_id, "codec", "h264", "text", "ffprobe")
        assert store.count(media_id) == 2

    def test_storing_again_replaces_the_value(self, store: MetadataStore, media_id: str) -> None:
        store.store_field(media_id, "width", "1920", "number", "ffprobe")
        store.store_field(media_id, "width", "1280", "number", "ffprobe")
        assert store.get_field(media_id, "width").field_value == "1280"
        assert store.count(media_id) == 1

    def test_result_is_stored(self, store: MetadataStore, media_id: str) -> None:
        result = ExtractionResult(
            path="/tmp/a.mp4", extractor="ffprobe", status=ExtractorStatus.OK,
            media_type=MediaType.VIDEO,
            fields=[
                FieldValue.from_raw("duration_seconds", "2.5", "ffprobe"),
                FieldValue.from_raw("codec", "h264", "ffprobe"),
            ],
        )
        assert store.store_result(media_id, result) == 2
        assert store.as_dict(media_id)["codec"] == "h264"

    def test_datetime_field_is_normalised_on_store(
        self, store: MetadataStore, media_id: str
    ) -> None:
        result = ExtractionResult(
            path="/tmp/a.jpg", extractor="exiftool", status=ExtractorStatus.OK,
            media_type=MediaType.IMAGE,
            fields=[
                FieldValue.from_raw("EXIF:DateTimeOriginal", "2024:05:01 12:30:00", "exiftool")
            ],
        )
        store.store_result(media_id, result)
        field = store.get_field(media_id, "EXIF:DateTimeOriginal")
        assert field.field_value == "2024-05-01T12:30:00Z"
        assert field.value_type == "datetime"

    def test_failed_extraction_stores_nothing(
        self, store: MetadataStore, media_id: str
    ) -> None:
        store.store_field(media_id, "width", "1920", "number", "ffprobe")
        result = ExtractionResult(
            path="/tmp/a.mp4", extractor="ffprobe", status=ExtractorStatus.FAILED,
            media_type=MediaType.VIDEO, detail="boom",
        )
        assert store.store_result(media_id, result) == 0
        """A failed tool must not wipe what was already known."""
        assert store.get_field(media_id, "width").field_value == "1920"

    def test_unavailable_extraction_stores_nothing(
        self, store: MetadataStore, media_id: str
    ) -> None:
        result = ExtractionResult(
            path="/tmp/a.jpg", extractor="exiftool", status=ExtractorStatus.UNAVAILABLE,
            media_type=MediaType.IMAGE,
        )
        assert store.store_result(media_id, result) == 0
        assert store.count(media_id) == 0

    def test_empty_fields_are_skipped(self, store: MetadataStore, media_id: str) -> None:
        result = ExtractionResult(
            path="/tmp/a.jpg", extractor="exiftool", status=ExtractorStatus.OK,
            media_type=MediaType.IMAGE,
            fields=[FieldValue.from_raw("empty", "", "exiftool")],
        )
        assert store.store_result(media_id, result) == 0

    def test_clear_extractor_fields(self, store: MetadataStore, media_id: str) -> None:
        store.store_field(media_id, "width", "1920", "number", "ffprobe")
        store.store_field(media_id, "codec", "h264", "text", "exiftool")
        store.clear_extractor_fields(media_id, "ffprobe")
        assert store.get_field(media_id, "width") is None
        assert store.get_field(media_id, "codec") is not None

    def test_delete_media_removes_all_fields(self, store: MetadataStore, media_id: str) -> None:
        store.store_field(media_id, "width", "1920", "number", "ffprobe")
        store.delete_media(media_id)
        assert store.count(media_id) == 0

    def test_number_property(self, store: MetadataStore, media_id: str) -> None:
        store.store_field(media_id, "width", "1920", "number", "ffprobe")
        assert store.get_field(media_id, "width").number == 1920.0

    def test_text_field_has_no_number(self, store: MetadataStore, media_id: str) -> None:
        store.store_field(media_id, "codec", "h264", "text", "ffprobe")
        assert store.get_field(media_id, "codec").number is None


class TestEndToEnd:
    @pytest.mark.skipif(FFPROBE is None, reason="ffprobe is not installed")
    def test_extract_and_store_from_a_real_video(
        self, db, store: MetadataStore, sample_mp4: Path
    ) -> None:
        source = db.path.parent / "source.mp4"
        sample_mp4.replace(source)
        digest = hash_file(source).content_hash
        media, _ = MediaService(db.connect()).register_file(source, digest)

        registry = ExtractorRegistry()
        results = registry.extract(source, media_type=MediaType.VIDEO)
        assert results and results[0].is_ok
        written = store.store_result(media.media_id, results[0])
        assert written > 0
        assert store.get_field(media.media_id, "codec").field_value == "h264"

    @pytest.mark.skipif(FFPROBE is None, reason="ffprobe is not installed")
    def test_re_extraction_refreshes_values(
        self, db, store: MetadataStore, sample_mp4: Path
    ) -> None:
        source = db.path.parent / "source.mp4"
        sample_mp4.replace(source)
        digest = hash_file(source).content_hash
        media, _ = MediaService(db.connect()).register_file(source, digest)

        extractor = FFprobeExtractor()
        first = extractor.extract(source)
        store.store_result(media.media_id, first)

        store.store_field(media.media_id, "codec", "wrong-codec", "text", "ffprobe")
        second = extractor.extract(source)
        store.store_result(media.media_id, second)
        assert store.get_field(media.media_id, "codec").field_value == "h264"

    def test_missing_exiftool_is_reported_not_fatal(self, db, media_id: str) -> None:
        registry = ExtractorRegistry(
            [ExifToolExtractor(executable="nope-tool"), FFprobeExtractor()]
        )
        result = registry.extract("/tmp/a.jpg", media_type=MediaType.IMAGE)[0]
        assert result.status is ExtractorStatus.UNAVAILABLE
        assert "nope-tool" in (result.detail or "")
