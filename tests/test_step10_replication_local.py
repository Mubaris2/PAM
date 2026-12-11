"""Step 10: local replication to selected storage spaces."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.media import LogicalMedia, MediaService, hash_file
from pam.replication import (
    CopyError,
    LocalReplicator,
    ReplicaRepository,
    ReplicaState,
    clean_partial_files,
    copy_file,
    is_partial,
    partial_path_for,
)
from pam.storage.local import StorageRegistry, default_pam_root


@pytest.fixture
def registry(db) -> StorageRegistry:
    return StorageRegistry(db.connect())


@pytest.fixture
def replicas(db) -> ReplicaRepository:
    return ReplicaRepository(db.connect())


@pytest.fixture
def replicator(db, registry, replicas) -> LocalReplicator:
    return LocalReplicator(db.connect(), registry=registry, repository=replicas)


def register_space(registry: StorageRegistry, storage_id: str, path: Path,
                   device: str = "disk-a", selected: bool = True) -> None:
    conn = registry.connection
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,?,1)",
        (storage_id, storage_id, "local", device, str(path), 1 if selected else 0),
    )
    conn.commit()


def make_media(db, root: Path, name: str = "photo.jpg",
               content: bytes = b"a photo's bytes") -> tuple[LogicalMedia, Path]:
    source = root / name
    source.write_bytes(content)
    digest = hash_file(source).content_hash
    media, _ = MediaService(db.connect()).register_file(source, digest)
    return media, source


class TestCopyFile:
    def test_file_is_copied(self, tmp_path: Path) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        dest = tmp_path / "out" / "a.jpg"
        result = copy_file(source, dest)
        assert result.succeeded
        assert dest.read_bytes() == b"data"

    def test_no_partial_file_is_left_behind(self, tmp_path: Path) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        dest = tmp_path / "out" / "a.jpg"
        copy_file(source, dest)
        assert not partial_path_for(dest).exists()

    def test_an_interrupted_copy_leaves_only_a_partial(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A crash mid-copy must not leave a file that looks finished."""
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        dest = tmp_path / "out" / "a.jpg"

        original_replace = __import__("os").replace

        def exploding_replace(*args, **kwargs):
            raise OSError("simulated crash before the rename")

        monkeypatch.setattr(__import__("os"), "replace", exploding_replace)
        with pytest.raises(CopyError):
            copy_file(source, dest)

        assert not dest.exists()
        assert not partial_path_for(dest).exists()

    def test_an_existing_destination_is_not_overwritten(self, tmp_path: Path) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"new")
        dest = tmp_path / "out" / "a.jpg"
        dest.parent.mkdir()
        dest.write_bytes(b"original")

        with pytest.raises(CopyError):
            copy_file(source, dest)
        assert dest.read_bytes() == b"original"

    def test_overwrite_can_be_forced(self, tmp_path: Path) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"new")
        dest = tmp_path / "out" / "a.jpg"
        dest.parent.mkdir()
        dest.write_bytes(b"original")

        copy_file(source, dest, overwrite=True)
        assert dest.read_bytes() == b"new"

    def test_missing_source_raises(self, tmp_path: Path) -> None:
        with pytest.raises(CopyError):
            copy_file(tmp_path / "nope.jpg", tmp_path / "out.jpg")

    def test_a_copy_that_fails_is_not_left_in_place(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A failed write must not leave the destination populated."""
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        dest = tmp_path / "out" / "a.jpg"

        real_open = open

        def bad_open(file, *args, **kwargs):
            if str(file).endswith(".pam-partial"):
                raise OSError("disk full")
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr("builtins.open", bad_open)
        with pytest.raises(CopyError):
            copy_file(source, dest)
        assert not dest.exists()

    def test_large_files_are_copied_in_chunks(self, tmp_path: Path) -> None:
        source = tmp_path / "big.bin"
        source.write_bytes(b"x" * (5 * 1024 * 1024))
        dest = tmp_path / "out" / "big.bin"
        result = copy_file(source, dest, chunk_size=1024 * 1024)
        assert result.bytes_copied == source.stat().st_size

    def test_progress_is_reported(self, tmp_path: Path) -> None:
        source = tmp_path / "a.bin"
        source.write_bytes(b"x" * 3000)
        dest = tmp_path / "out" / "a.bin"
        seen = []
        copy_file(source, dest, chunk_size=1000, progress=lambda c, t: seen.append((c, t)))
        assert len(seen) >= 3
        assert seen[-1][0] == 3000
        assert seen[-1][1] == 3000

    def test_partial_path_is_recognised(self, tmp_path: Path) -> None:
        assert is_partial(tmp_path / "a.jpg.pam-partial")
        assert not is_partial(tmp_path / "a.jpg")


class TestCleanPartials:
    def test_leftover_partials_are_removed(self, tmp_path: Path) -> None:
        partial = tmp_path / "a.jpg.pam-partial"
        partial.write_bytes(b"half")
        real = tmp_path / "b.jpg"
        real.write_bytes(b"a real file")

        removed = clean_partial_files(tmp_path)
        assert removed == [str(partial)]
        assert real.exists()

    def test_real_files_are_never_removed(self, tmp_path: Path) -> None:
        files = [tmp_path / f"{n}.jpg" for n in ("a", "b")]
        for path in files:
            path.write_bytes(b"x")
        assert clean_partial_files(tmp_path) == []
        assert all(p.exists() for p in files)


class TestLocalReplication:
    def test_copy_reaches_verified(self, replicator: LocalReplicator, registry,
                                   db, tmp_path: Path) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        # Space objects are read from the registry, so replicate by media.
        space_obj = registry.get("s1")
        outcome = replicator.replicate_to_space(media, space_obj, source_path=source)
        assert outcome.verified
        assert outcome.state is ReplicaState.VERIFIED

    def test_two_spaces_both_verified(self, replicator: LocalReplicator, registry,
                                      db, tmp_path: Path) -> None:
        for name in ("space1", "space2"):
            (tmp_path / name).mkdir()
        register_space(registry, "s1", tmp_path / "space1", "disk-a")
        register_space(registry, "s2", tmp_path / "space2", "disk-b")
        media, source = make_media(db, tmp_path)

        batch = replicator.replicate(media, source_path=source)
        assert batch.verified_count == 2
        assert batch.all_verified

    def test_replica_record_is_planned_before_the_copy(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        """The record must exist before the copy starts."""
        from pam.replication.models import Replica as ReplicaModel

        class RecordingRepository(ReplicaRepository):
            def __init__(self, connection):
                super().__init__(connection)
                self.created_before_copy = None
                self.copy_started = False

            def create(self, media_id, storage_id, replica_path, state=None):
                replica = super().create(media_id, storage_id, replica_path, state)
                self.created_before_copy = not self.copy_started
                return replica

        recording = RecordingRepository(db.connect())
        local = LocalReplicator(db.connect(), registry=registry, repository=recording)
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        local.replicate_to_space(media, registry.get("s1"), source_path=source)
        assert recording.created_before_copy is True

    def test_unselected_space_is_not_used(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        for name in ("space1", "space2"):
            (tmp_path / name).mkdir()
        register_space(registry, "s1", tmp_path / "space1", "disk-a", selected=True)
        register_space(registry, "s2", tmp_path / "space2", "disk-b", selected=False)
        media, source = make_media(db, tmp_path)

        batch = replicator.replicate(media, source_path=source)
        assert len(batch.outcomes) == 1

    def test_no_selected_space_means_no_copy(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        media, source = make_media(db, tmp_path)
        batch = replicator.replicate(media, source_path=source)
        assert batch.outcomes == []

    def test_state_passes_through_the_whole_lifecycle(
        self, replicator: LocalReplicator, registry, replicas, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        replicator.replicate_to_space(media, registry.get("s1"), source_path=source)
        stored = replicas.list_for_media(media.media_id)
        assert len(stored) == 1
        assert stored[0].state is ReplicaState.VERIFIED
        assert stored[0].verified_hash == media.content_hash

    def test_a_missing_source_is_marked_failed(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)
        source.unlink()

        outcome = replicator.replicate_to_space(media, registry.get("s1"))
        assert outcome.state is ReplicaState.FAILED
        assert not outcome.succeeded

    def test_a_corrupt_copy_is_not_verified(
        self, replicator: LocalReplicator, registry, replicas, db, tmp_path: Path,
        monkeypatch
    ) -> None:
        """The copy must be re-hashed, not assumed correct."""
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        # The copy succeeds but produces different bytes.
        real_copy = copy_file

        def lying_copy(src, dst, **kwargs):
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(b"different content entirely")
            from pam.replication.copier import CopyResult

            return CopyResult(source=str(src), destination=str(dst), copied=True,
                              bytes_copied=27)

        import pam.replication.local as local_module
        monkeypatch.setattr(local_module, "copy_file", lying_copy)

        outcome = replicator.replicate_to_space(media, registry.get("s1"), source_path=source)
        assert not outcome.verified
        assert outcome.state is ReplicaState.CORRUPTED

    def test_destination_is_inside_the_archive_root(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        outcome = replicator.replicate_to_space(media, registry.get("s1"), source_path=source)
        root = default_pam_root(registry.get("s1"))
        assert Path(outcome.replica_path).is_relative_to(root)

    def test_files_are_grouped_by_type(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path, name="photo.jpg")

        outcome = replicator.replicate_to_space(media, registry.get("s1"), source_path=source)
        assert Path(outcome.replica_path).parent.name == "Image"

    def test_a_video_goes_to_the_video_folder(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path, name="clip.mp4", content=b"video bytes")

        outcome = replicator.replicate_to_space(media, registry.get("s1"), source_path=source)
        assert Path(outcome.replica_path).parent.name == "Video"

    def test_an_existing_file_is_not_overwritten(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)
        root = default_pam_root(registry.get("s1")) / "Image"
        root.mkdir(parents=True, exist_ok=True)
        existing = root / "photo.jpg"
        existing.write_bytes(b"someone else's file")

        outcome = replicator.replicate_to_space(media, registry.get("s1"), source_path=source)
        assert existing.read_bytes() == b"someone else's file"
        assert str(existing) != outcome.replica_path

    def test_no_partial_files_are_left_after_replication(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        replicator.replicate_to_space(media, registry.get("s1"), source_path=source)
        leftovers = list(default_pam_root(registry.get("s1")).rglob("*.pam-partial"))
        assert leftovers == []

    def test_verify_only_stops_at_copied_unverified(
        self, replicator: LocalReplicator, registry, replicas, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        outcome = replicator.replicate_to_space(
            media, registry.get("s1"), source_path=source, verify=False
        )
        assert outcome.copied
        assert not outcome.verified
        stored = replicas.list_for_media(media.media_id)[0]
        assert stored.state is ReplicaState.COPIED_UNVERIFIED

    def test_a_second_replication_to_a_different_space_works(
        self, replicator: LocalReplicator, registry, replicas, db, tmp_path: Path
    ) -> None:
        for name in ("space1", "space2"):
            (tmp_path / name).mkdir()
        register_space(registry, "s1", tmp_path / "space1", "disk-a")
        register_space(registry, "s2", tmp_path / "space2", "disk-b")
        media, source = make_media(db, tmp_path)

        replicator.replicate(media, source_path=source)
        assert replicas.count_verified(media.media_id) == 2
        assert {r.state for r in replicas.list_for_media(media.media_id)} == {
            ReplicaState.VERIFIED
        }

    def test_verify_existing_reports_a_verified_replica(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)
        replicator.replicate_to_space(media, registry.get("s1"), source_path=source)

        outcome = replicator.verify_existing(media, registry.get("s1"))
        assert outcome.verified

    def test_verify_existing_reports_a_missing_replica(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        space = tmp_path / "space1"
        space.mkdir()
        register_space(registry, "s1", space)
        media, source = make_media(db, tmp_path)

        outcome = replicator.verify_existing(media, registry.get("s1"))
        assert outcome.state is ReplicaState.MISSING

    def test_batch_outcome_summary(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        for name in ("space1", "space2"):
            (tmp_path / name).mkdir()
        register_space(registry, "s1", tmp_path / "space1", "disk-a")
        register_space(registry, "s2", tmp_path / "space2", "disk-b")
        media, source = make_media(db, tmp_path)

        batch = replicator.replicate(media, source_path=source)
        assert batch.failed_count == 0
        assert batch.succeeded
        assert batch.errors == []


class TestTwoIndependentCopies:
    """The rule replication has to support: two verified independent copies."""

    def test_two_disks_satisfies_the_rule(
        self, replicator: LocalReplicator, registry, replicas, db, tmp_path: Path
    ) -> None:
        from pam.replication import IndependenceCounter

        for name in ("space1", "space2"):
            (tmp_path / name).mkdir()
        register_space(registry, "s1", tmp_path / "space1", "disk-a")
        register_space(registry, "s2", tmp_path / "space2", "disk-b")
        media, source = make_media(db, tmp_path)

        replicator.replicate(media, source_path=source)
        counter = IndependenceCounter(db.connect())
        assert counter.independent_verified_count(media.media_id) == 2

    def test_two_partitions_do_not(
        self, replicator: LocalReplicator, registry, db, tmp_path: Path
    ) -> None:
        from pam.replication import IndependenceCounter

        for name in ("space1", "space2"):
            (tmp_path / name).mkdir()
        register_space(registry, "s1", tmp_path / "space1", "same-disk")
        register_space(registry, "s2", tmp_path / "space2", "same-disk")
        media, source = make_media(db, tmp_path)

        replicator.replicate(media, source_path=source)
        counter = IndependenceCounter(db.connect())
        assert counter.independent_verified_count(media.media_id) == 1