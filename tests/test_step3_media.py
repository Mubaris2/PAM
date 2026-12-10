"""Step 3: content hashing, logical media identity, duplicate detection."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from pam.media import (
    HashingError,
    LogicalMedia,
    MediaService,
    MediaType,
    archive_relative_path,
    classify_media,
    find_existing_collision,
    hash_bytes,
    hash_file,
    hashes_match,
    new_media_id,
    resolve_collision_in_directory,
    sanitize_filename,
    unique_filename,
)


@pytest.fixture
def service(db) -> MediaService:
    return MediaService(db.connect())


class TestHashing:
    def test_hash_matches_hashlib(self, tmp_path: Path) -> None:
        target = tmp_path / "a.bin"
        target.write_bytes(b"hello pam")
        result = hash_file(target)
        assert result.content_hash == hashlib.sha256(b"hello pam").hexdigest()

    def test_hash_is_stable_across_calls(self, tmp_path: Path) -> None:
        target = tmp_path / "a.bin"
        target.write_bytes(b"stable content")
        assert hash_file(target).content_hash == hash_file(target).content_hash

    def test_different_content_gives_different_hash(self, tmp_path: Path) -> None:
        first = tmp_path / "a.bin"
        second = tmp_path / "b.bin"
        first.write_bytes(b"one")
        second.write_bytes(b"two")
        assert hash_file(first).content_hash != hash_file(second).content_hash

    def test_empty_file_hashes_correctly(self, tmp_path: Path) -> None:
        target = tmp_path / "empty.bin"
        target.write_bytes(b"")
        result = hash_file(target)
        assert result.content_hash == hashlib.sha256(b"").hexdigest()
        assert result.size_bytes == 0

    def test_size_is_reported(self, tmp_path: Path) -> None:
        target = tmp_path / "a.bin"
        target.write_bytes(b"x" * 1234)
        assert hash_file(target).size_bytes == 1234

    def test_large_file_hashes_in_chunks(self, tmp_path: Path) -> None:
        target = tmp_path / "big.bin"
        target.write_bytes(b"y" * (1024 * 1024 + 17))
        result = hash_file(target, chunk_size=4096)
        assert result.content_hash == hashlib.sha256(b"y" * (1024 * 1024 + 17)).hexdigest()

    def test_progress_is_reported(self, tmp_path: Path) -> None:
        target = tmp_path / "a.bin"
        target.write_bytes(b"z" * 10000)
        calls: list[tuple[int, int]] = []
        hash_file(target, chunk_size=1000, progress=lambda done, total: calls.append((done, total)))
        assert calls
        assert calls[-1][0] == 10000
        assert calls[-1][1] == 10000
        assert all(done <= total for done, total in calls)

    def test_progress_is_monotonic(self, tmp_path: Path) -> None:
        target = tmp_path / "a.bin"
        target.write_bytes(b"z" * 5000)
        calls: list[int] = []
        hash_file(target, chunk_size=500, progress=lambda done, total: calls.append(done))
        assert calls == sorted(calls)

    def test_missing_file_raises(self, tmp_path: Path) -> None:
        with pytest.raises(HashingError):
            hash_file(tmp_path / "nope.bin")

    def test_directory_raises(self, tmp_path: Path) -> None:
        with pytest.raises(HashingError):
            hash_file(tmp_path)

    def test_unsupported_algorithm_raises(self, tmp_path: Path) -> None:
        target = tmp_path / "a.bin"
        target.write_bytes(b"x")
        with pytest.raises(HashingError):
            hash_file(target, algorithm="not-a-real-algorithm")

    def test_cancellation_stops_hashing(self, tmp_path: Path) -> None:
        target = tmp_path / "big.bin"
        target.write_bytes(b"z" * 100000)
        with pytest.raises(HashingError):
            hash_file(target, chunk_size=1000, should_cancel=lambda: True)

    def test_hash_bytes_helper(self) -> None:
        assert hash_bytes(b"abc") == hashlib.sha256(b"abc").hexdigest()

    def test_hashes_match_requires_both_present(self) -> None:
        """An unknown hash must never count as a verification match."""
        assert hashes_match("abc", "abc")
        assert hashes_match("ABC", "abc")
        assert not hashes_match(None, "abc")
        assert not hashes_match("abc", None)
        assert not hashes_match(None, None)
        assert not hashes_match("", "")


class TestClassification:
    def test_images_are_classified(self) -> None:
        for name in ("a.jpg", "b.JPEG", "c.png", "d.heic", "e.tif"):
            assert classify_media(name) is MediaType.IMAGE

    def test_videos_are_classified(self) -> None:
        for name in ("a.mp4", "b.MOV", "c.mkv", "d.webm"):
            assert classify_media(name) is MediaType.VIDEO

    def test_other_files_are_unsupported(self) -> None:
        for name in ("a.txt", "b.pdf", "c.docx", "noextension"):
            assert classify_media(name) is MediaType.UNSUPPORTED

    def test_classification_uses_path(self) -> None:
        assert classify_media(Path("/x/y/photo.jpg")) is MediaType.IMAGE


class TestSanitize:
    def test_path_separators_are_replaced(self) -> None:
        assert "/" not in sanitize_filename("a/b.jpg")

    def test_unsafe_characters_are_replaced(self) -> None:
        cleaned = sanitize_filename('a:b*c?d"e<f>g|h.jpg')
        for char in ':*?"<>|':
            assert char not in cleaned

    def test_empty_name_gets_fallback(self) -> None:
        assert sanitize_filename("") == "media"
        assert sanitize_filename("   ") == "media"

    def test_normal_name_is_unchanged(self) -> None:
        assert sanitize_filename("photo 2024.jpg") == "photo 2024.jpg"


class TestUniqueFilenames:
    def test_unused_name_is_kept(self) -> None:
        assert unique_filename("photo.jpg") == "photo.jpg"

    def test_taken_name_gets_numeric_suffix(self) -> None:
        assert unique_filename("photo.jpg", existing_paths={"photo.jpg"}) == "photo (2).jpg"

    def test_second_collision_increments(self) -> None:
        taken = {"photo.jpg", "photo (2).jpg"}
        assert unique_filename("photo.jpg", existing_paths=taken) == "photo (3).jpg"

    def test_collision_preserves_extension(self) -> None:
        result = unique_filename("my.photo.jpg", existing_paths={"my.photo.jpg"})
        assert result.endswith(".jpg")
        assert result == "my.photo (2).jpg"

    def test_existing_suffix_continues_sequence(self) -> None:
        taken = {"photo.jpg", "photo (2).jpg"}
        assert unique_filename("photo (2).jpg", existing_paths=taken) == "photo (3).jpg"

    def test_no_extension_works(self) -> None:
        assert unique_filename("README", existing_paths={"README"}) == "README (2)"

    def test_name_set_is_respected(self) -> None:
        assert unique_filename("photo.jpg", taken={"photo.jpg"}) == "photo (2).jpg"

    def test_resolve_collision_in_real_directory(self, tmp_path: Path) -> None:
        (tmp_path / "photo.jpg").write_text("x")
        assert resolve_collision_in_directory("photo.jpg", tmp_path) == "photo (2).jpg"

    def test_find_existing_collision_reports_conflict(self, tmp_path: Path) -> None:
        target = tmp_path / "photo.jpg"
        target.write_text("x")
        collision = find_existing_collision("photo.jpg", tmp_path)
        assert collision is not None
        assert collision[0] == "photo.jpg"

    def test_find_existing_collision_returns_none_when_free(self, tmp_path: Path) -> None:
        assert find_existing_collision("photo.jpg", tmp_path) is None

    def test_collision_does_not_change_media_id(self, service, tmp_path: Path) -> None:
        """The name on disk may change; the media id never does."""
        source = tmp_path / "photo.jpg"
        source.write_bytes(b"content")
        media, _ = service.register_file(source, hash_file(source).content_hash)

        dest = tmp_path / "dest"
        dest.mkdir()
        (dest / "photo.jpg").write_bytes(b"other file")
        chosen = service.unique_name_for(media, dest)

        assert chosen == "photo (2).jpg"
        assert media.media_id == service.find_by_hash(media.content_hash).media_id


class TestLogicalMedia:
    def test_register_creates_item(self, service, tmp_path: Path) -> None:
        source = tmp_path / "photo.jpg"
        source.write_bytes(b"data")
        media, created = service.register_file(source, hash_file(source).content_hash)
        assert created is True
        assert media.original_filename == "photo.jpg"
        assert media.original_source_path == str(source)
        assert media.size_bytes == 4

    def test_media_id_is_stable(self, service, tmp_path: Path) -> None:
        source = tmp_path / "photo.jpg"
        source.write_bytes(b"data")
        media, _ = service.register_file(source, hash_file(source).content_hash)
        found = service.find_by_hash(media.content_hash)
        assert found is not None
        assert found.media_id == media.media_id

    def test_duplicate_content_is_one_item(self, service, tmp_path: Path) -> None:
        """Identical files are one logical item, not two."""
        first = tmp_path / "a.jpg"
        second = tmp_path / "b.jpg"
        first.write_bytes(b"identical")
        second.write_bytes(b"identical")
        digest = hash_file(first).content_hash

        media_a, created_a = service.register_file(first, digest)
        media_b, created_b = service.register_file(second, digest)

        assert created_a is True
        assert created_b is False
        assert media_a.media_id == media_b.media_id
        assert service.count() == 1

    def test_duplicate_records_second_source(self, service, tmp_path: Path) -> None:
        first = tmp_path / "a.jpg"
        second = tmp_path / "b.jpg"
        first.write_bytes(b"identical")
        second.write_bytes(b"identical")
        digest = hash_file(first).content_hash

        service.register_file(first, digest)
        media, _ = service.register_file(second, digest)
        sources = service.sources_for(media)
        assert str(first) in sources
        assert str(second) in sources

    def test_different_content_creates_two_items(self, service, tmp_path: Path) -> None:
        first = tmp_path / "a.jpg"
        second = tmp_path / "b.jpg"
        first.write_bytes(b"one")
        second.write_bytes(b"two")
        service.register_file(first, hash_file(first).content_hash)
        service.register_file(second, hash_file(second).content_hash)
        assert service.count() == 2

    def test_database_rejects_duplicate_hash(self, db) -> None:
        """Even bypassing the repository, a duplicate hash cannot be stored."""
        conn = db.connect()
        conn.execute(
            "INSERT INTO logical_media (media_id, content_hash, original_filename, "
            "media_type) VALUES ('m1','samehash','a.jpg','image')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO logical_media (media_id, content_hash, original_filename, "
                "media_type) VALUES ('m2','samehash','b.jpg','image')"
            )

    def test_find_duplicate_helper(self, service, tmp_path: Path) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        digest = hash_file(source).content_hash
        assert service.find_by_hash(digest) is None
        service.register_file(source, digest)
        assert service.find_by_hash(digest) is not None

    def test_original_filename_is_preserved(self, service, tmp_path: Path) -> None:
        source = tmp_path / "My Holiday Photo.jpg"
        source.write_bytes(b"data")
        media, _ = service.register_file(source, hash_file(source).content_hash)
        assert media.original_filename == "My Holiday Photo.jpg"

    def test_list_all_returns_items(self, service, tmp_path: Path) -> None:
        for i in range(3):
            source = tmp_path / f"file{i}.jpg"
            source.write_bytes(f"data{i}".encode())
            service.register_file(source, hash_file(source).content_hash)
        assert len(service.list_all()) == 3

    def test_new_media_ids_are_unique(self) -> None:
        ids = {new_media_id() for _ in range(1000)}
        assert len(ids) == 1000


class TestArchiveLayout:
    def test_image_goes_to_image_folder(self) -> None:
        media = LogicalMedia(
            media_id="m1", content_hash="h", original_filename="a.jpg",
            media_type=MediaType.IMAGE,
        )
        assert archive_relative_path(media) == Path("Image/a.jpg")

    def test_video_goes_to_video_folder(self) -> None:
        media = LogicalMedia(
            media_id="m1", content_hash="h", original_filename="a.mp4",
            media_type=MediaType.VIDEO,
        )
        assert archive_relative_path(media) == Path("Video/a.mp4")

    def test_unsupported_gets_own_folder(self) -> None:
        media = LogicalMedia(
            media_id="m1", content_hash="h", original_filename="a.txt",
            media_type=MediaType.UNSUPPORTED,
        )
        assert archive_relative_path(media) == Path("Unsupported/a.txt")

    def test_unsafe_filename_is_sanitized_in_layout(self) -> None:
        media = LogicalMedia(
            media_id="m1", content_hash="h", original_filename="a:b.jpg",
            media_type=MediaType.IMAGE,
        )
        assert ":" not in str(archive_relative_path(media))
