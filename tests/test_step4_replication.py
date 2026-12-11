"""Step 4: replica state machine, verification, and independence counting."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from pam.media import MediaService, hash_file
from pam.replication import (
    IndependenceCounter,
    InvalidTransition,
    ReplicaRepository,
    ReplicaState,
    ReplicaVerifier,
    can_transition,
    describe_transitions,
    is_countable,
    is_healthy,
)


@pytest.fixture
def replicas(db) -> ReplicaRepository:
    return ReplicaRepository(db.connect())


@pytest.fixture
def counter(db) -> IndependenceCounter:
    return IndependenceCounter(db.connect())


def register_storage(conn, storage_id: str, device_id: str, *, available=True,
                     verified=True, cloud=False, selected=True) -> None:
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,?,?)",
        (
            storage_id,
            storage_id,
            "cloud" if cloud else "local",
            device_id,
            1 if available else 0,
            1 if selected else 0,
            1 if verified else 0,
        ),
    )
    conn.commit()


def make_media(db, content: bytes = b"media-content") -> tuple[str, str]:
    conn = db.connect()
    service = MediaService(conn)
    source = Path(db.path).parent / "source.jpg"
    source.write_bytes(content)
    digest = hash_file(source).content_hash
    media, _ = service.register_file(source, digest)
    return media.media_id, digest


@pytest.fixture
def media_id(db) -> str:
    """A real logical media item, so FK constraints are satisfied."""
    identifier, _ = make_media(db)
    return identifier


@pytest.fixture
def storage_id(db) -> str:
    """A registered storage space, so FK constraints are satisfied."""
    register_storage(db.connect(), "s1", "disk-a")
    return "s1"


class TestStateMachine:
    def test_planned_can_start_copying(self) -> None:
        assert can_transition(ReplicaState.PLANNED, ReplicaState.COPYING)

    def test_copying_can_become_unverified(self) -> None:
        assert can_transition(ReplicaState.COPYING, ReplicaState.COPIED_UNVERIFIED)

    def test_unverified_can_become_verified(self) -> None:
        assert can_transition(ReplicaState.COPIED_UNVERIFIED, ReplicaState.VERIFIED)

    def test_verified_can_become_missing(self) -> None:
        assert can_transition(ReplicaState.VERIFIED, ReplicaState.MISSING)

    def test_verified_can_become_corrupted(self) -> None:
        assert can_transition(ReplicaState.VERIFIED, ReplicaState.CORRUPTED)

    def test_verified_cannot_go_back_to_copying(self) -> None:
        """A verified copy must not silently restart a copy operation."""
        assert not can_transition(ReplicaState.VERIFIED, ReplicaState.COPYING)

    def test_verified_cannot_go_back_to_planned(self) -> None:
        assert not can_transition(ReplicaState.VERIFIED, ReplicaState.PLANNED)

    def test_planned_cannot_jump_to_verified(self) -> None:
        """A copy must actually happen and be checked first."""
        assert not can_transition(ReplicaState.PLANNED, ReplicaState.VERIFIED)

    def test_unverified_cannot_jump_to_planned(self) -> None:
        assert not can_transition(ReplicaState.COPIED_UNVERIFIED, ReplicaState.PLANNED)

    def test_only_verified_is_healthy(self) -> None:
        assert is_healthy(ReplicaState.VERIFIED)
        for state in ReplicaState:
            if state is not ReplicaState.VERIFIED:
                assert not is_healthy(state)

    def test_only_verified_counts(self) -> None:
        """No other state may count toward the two-copy rule."""
        assert is_countable(ReplicaState.VERIFIED)
        for state in ReplicaState:
            if state is not ReplicaState.VERIFIED:
                assert not is_countable(state)

    def test_describe_transitions_is_readable(self) -> None:
        text = describe_transitions()
        assert "planned" in text
        assert "verified" in text

    def test_every_state_has_a_transition_entry(self) -> None:
        from pam.replication.state_machine import TRANSITIONS

        assert set(TRANSITIONS) == set(ReplicaState)


class TestReplicaLifecycle:
    def test_create_starts_planned(self, replicas, media_id, storage_id) -> None:
        replica = replicas.create(media_id, storage_id, "/tmp/a.jpg")
        assert replica.state is ReplicaState.PLANNED

    def test_full_happy_path(self, replicas, media_id, storage_id) -> None:
        replica = replicas.create(media_id, storage_id, "/tmp/a.jpg")
        replica = replicas.transition(replica, ReplicaState.COPYING)
        assert replica.state is ReplicaState.COPYING
        replica = replicas.transition(replica, ReplicaState.COPIED_UNVERIFIED)
        assert replica.state is ReplicaState.COPIED_UNVERIFIED
        replica = replicas.transition(replica, ReplicaState.VERIFIED)
        assert replica.state is ReplicaState.VERIFIED
        assert replica.verified_at is not None

    def test_illegal_transition_is_rejected(self, replicas, media_id, storage_id) -> None:
        replica = replicas.create(media_id, storage_id, "/tmp/a.jpg")
        with pytest.raises(InvalidTransition):
            replicas.transition(replica, ReplicaState.VERIFIED)

    def test_rejected_transition_does_not_change_the_row(self, replicas, media_id, storage_id) -> None:
        replica = replicas.create(media_id, storage_id, "/tmp/a.jpg")
        with pytest.raises(InvalidTransition):
            replicas.transition(replica, ReplicaState.VERIFIED)
        stored = replicas.get(media_id, storage_id, "/tmp/a.jpg")
        assert stored is not None
        assert stored.state is ReplicaState.PLANNED

    def test_transition_records_detail(self, replicas, media_id, storage_id) -> None:
        replica = replicas.create(media_id, storage_id, "/tmp/a.jpg")
        replica = replicas.transition(
            replica, ReplicaState.COPYING, detail="started"
        )
        assert replica.state_detail == "started"

    def test_list_for_media(self, replicas, db) -> None:
        media_id, _ = make_media(db)
        register_storage(db.connect(), "s1", "disk-a")
        register_storage(db.connect(), "s2", "disk-b")
        replicas.create(media_id, "s1", "/tmp/a.jpg")
        replicas.create(media_id, "s2", "/tmp/b.jpg")
        assert len(replicas.list_for_media(media_id)) == 2

    def test_list_by_state(self, replicas, db) -> None:
        media_id, _ = make_media(db)
        register_storage(db.connect(), "s1", "disk-a")
        replica = replicas.create(media_id, "s1", "/tmp/a.jpg")
        replicas.transition(replica, ReplicaState.COPYING)
        assert len(replicas.list_by_state(ReplicaState.COPYING)) == 1
        assert len(replicas.list_by_state(ReplicaState.VERIFIED)) == 0

    def test_count_verified(self, replicas, db) -> None:
        media_id, _ = make_media(db)
        register_storage(db.connect(), "s1", "disk-a")
        replica = replicas.create(media_id, "s1", "/tmp/a.jpg")
        replicas.transition(replica, ReplicaState.COPYING)
        replicas.transition(replica, ReplicaState.COPIED_UNVERIFIED)
        replicas.transition(replica, ReplicaState.VERIFIED)
        assert replicas.count_verified(media_id) == 1

    def test_replica_requires_registered_storage(self, replicas, db) -> None:
        """The FK must stop a replica pointing at an unregistered space."""
        media_id, _ = make_media(db)
        with pytest.raises(sqlite3.IntegrityError):
            replicas.create(media_id, "not-registered", "/tmp/a.jpg")

    def test_replica_requires_known_media(self, replicas) -> None:
        with pytest.raises(sqlite3.IntegrityError):
            replicas.create("no-such-media", "s1", "/tmp/a.jpg")


class TestVerification:
    def test_matching_file_verifies(self, tmp_path: Path, db) -> None:
        media_id, digest = make_media(db)
        replica_file = tmp_path / "copy.jpg"
        replica_file.write_bytes(b"media-content")

        from pam.replication.models import Replica

        replica = Replica(media_id=media_id, storage_id="s1",
                          replica_path=str(replica_file))
        result = ReplicaVerifier().verify(replica, digest)
        assert result.is_verified
        assert result.actual_hash == digest

    def test_different_content_is_corrupted(self, tmp_path: Path, db) -> None:
        media_id, digest = make_media(db)
        replica_file = tmp_path / "copy.jpg"
        replica_file.write_bytes(b"different bytes")

        from pam.replication.models import Replica

        replica = Replica(media_id=media_id, storage_id="s1",
                          replica_path=str(replica_file))
        result = ReplicaVerifier().verify(replica, digest)
        assert result.is_corrupted
        assert result.actual_hash != digest

    def test_missing_file_is_missing(self, tmp_path: Path, db) -> None:
        media_id, digest = make_media(db)
        from pam.replication.models import Replica

        replica = Replica(media_id=media_id, storage_id="s1",
                          replica_path=str(tmp_path / "gone.jpg"))
        result = ReplicaVerifier().verify(replica, digest)
        assert result.is_missing

    def test_directory_is_corrupted(self, tmp_path: Path, db) -> None:
        media_id, digest = make_media(db)
        from pam.replication.models import Replica

        replica = Replica(media_id=media_id, storage_id="s1",
                          replica_path=str(tmp_path))
        result = ReplicaVerifier().verify(replica, digest)
        assert result.is_corrupted

    def test_empty_file_does_not_verify_against_real_content(self, tmp_path, db) -> None:
        media_id, digest = make_media(db)
        from pam.replication.models import Replica

        empty = tmp_path / "empty.jpg"
        empty.write_bytes(b"")
        replica = Replica(media_id=media_id, storage_id="s1", replica_path=str(empty))
        assert not ReplicaVerifier().verify(replica, digest).is_verified

    def test_verification_does_not_trust_previous_state(self, tmp_path, db) -> None:
        """A file that changed since the last check must fail now."""
        media_id, digest = make_media(db)
        replica_file = tmp_path / "copy.jpg"
        replica_file.write_bytes(b"media-content")

        from pam.replication.models import Replica

        replica = Replica(media_id=media_id, storage_id="s1",
                          replica_path=str(replica_file),
                          state=ReplicaState.VERIFIED)
        assert ReplicaVerifier().verify(replica, digest).is_verified

        replica_file.write_bytes(b"tampered")
        assert ReplicaVerifier().verify(replica, digest).is_corrupted

    def test_check_file_matches_helper(self, tmp_path: Path, db) -> None:
        _, digest = make_media(db)
        target = tmp_path / "a.jpg"
        target.write_bytes(b"media-content")
        verifier = ReplicaVerifier()
        assert verifier.check_file_matches(target, digest)
        target.write_bytes(b"other")
        assert not verifier.check_file_matches(target, digest)


class TestApplyVerification:
    def test_result_updates_replica_state(self, replicas, db, tmp_path) -> None:
        media_id, digest = make_media(db)
        replica_file = tmp_path / "copy.jpg"
        replica_file.write_bytes(b"media-content")
        register_storage(db.connect(), "s1", "disk-a")

        replica = replicas.create(media_id, "s1", str(replica_file))
        replicas.transition(replica, ReplicaState.COPYING)
        replicas.transition(replica, ReplicaState.COPIED_UNVERIFIED)

        result = ReplicaVerifier().verify(replica, digest)
        updated = replicas.apply_verification(replica, result)
        assert updated.state is ReplicaState.VERIFIED

    def test_corruption_result_updates_replica_state(self, replicas, db, tmp_path) -> None:
        media_id, digest = make_media(db)
        replica_file = tmp_path / "copy.jpg"
        replica_file.write_bytes(b"tampered")
        register_storage(db.connect(), "s1", "disk-a")

        replica = replicas.create(media_id, "s1", str(replica_file))
        replicas.transition(replica, ReplicaState.COPYING)
        replicas.transition(replica, ReplicaState.COPIED_UNVERIFIED)

        result = ReplicaVerifier().verify(replica, digest)
        updated = replicas.apply_verification(replica, result)
        assert updated.state is ReplicaState.CORRUPTED

    def test_verified_replica_going_missing_is_allowed(self, replicas, db, tmp_path) -> None:
        media_id, digest = make_media(db)
        replica_file = tmp_path / "copy.jpg"
        replica_file.write_bytes(b"media-content")
        register_storage(db.connect(), "s1", "disk-a")

        replica = replicas.create(media_id, "s1", str(replica_file))
        for state in (ReplicaState.COPYING, ReplicaState.COPIED_UNVERIFIED,
                      ReplicaState.VERIFIED):
            replica = replicas.transition(replica, state)

        replica_file.unlink()
        updated = replicas.apply_verification(replica, ReplicaVerifier().verify(replica, digest))
        assert updated.state is ReplicaState.MISSING


class TestMarkStorageMissing:
    def test_unavailable_device_invalidates_its_replicas(self, replicas, db) -> None:
        """A disconnected device must not keep counting as healthy."""
        media_id, _ = make_media(db)
        register_storage(db.connect(), "s1", "disk-a")
        register_storage(db.connect(), "s2", "disk-b")

        r1 = replicas.create(media_id, "s1", "/tmp/a.jpg")
        r2 = replicas.create(media_id, "s2", "/tmp/b.jpg")
        for replica in (r1, r2):
            replicas.transition(replica, ReplicaState.COPYING)
            replicas.transition(replica, ReplicaState.COPIED_UNVERIFIED)
            replicas.transition(replica, ReplicaState.VERIFIED)

        changed = replicas.mark_storage_missing("s1", detail="device disconnected")
        assert changed == 1

        assert replicas.get(media_id, "s1", "/tmp/a.jpg").state is ReplicaState.MISSING
        assert replicas.get(media_id, "s2", "/tmp/b.jpg").state is ReplicaState.VERIFIED

    def test_already_missing_is_not_reported_again(self, replicas, db) -> None:
        media_id, _ = make_media(db)
        register_storage(db.connect(), "s1", "disk-a")
        replica = replicas.create(media_id, "s1", "/tmp/a.jpg")
        replicas.transition(replica, ReplicaState.MISSING)
        assert replicas.mark_storage_missing("s1") == 0


class TestIndependence:
    """The two-verified-independent-copy rule."""

    def _verified_replica(self, db, replicas, counter, media_id, storage_id, device_id,
                          path="/tmp/x.jpg", storage_available=True, storage_verified=True):
        register_storage(db.connect(), storage_id, device_id,
                         available=storage_available, verified=storage_verified)
        replica = replicas.create(media_id, storage_id, path)
        replicas.transition(replica, ReplicaState.COPYING)
        replicas.transition(replica, ReplicaState.COPIED_UNVERIFIED)
        replicas.transition(replica, ReplicaState.VERIFIED)

    def test_two_disks_gives_two_copies(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s2", "disk-b", "/tmp/b.jpg")
        assert counter.independent_verified_count(media_id) == 2
        assert counter.has_two_independent_copies(media_id)

    def test_two_partitions_same_disk_gives_one_copy(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s2", "disk-a", "/tmp/b.jpg")
        assert counter.independent_verified_count(media_id) == 1
        assert not counter.has_two_independent_copies(media_id)

    def test_unverified_storage_does_not_count(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s2", "disk-b",
                               "/tmp/b.jpg", storage_verified=False)
        assert counter.independent_verified_count(media_id) == 1

    def test_unavailable_storage_does_not_count(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s2", "disk-b",
                               "/tmp/b.jpg", storage_available=False)
        assert counter.independent_verified_count(media_id) == 1

    def test_unverified_replica_does_not_count(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        register_storage(db.connect(), "s2", "disk-b")
        replicas.create(media_id, "s2", "/tmp/b.jpg")
        assert counter.independent_verified_count(media_id) == 1

    def test_missing_replica_does_not_count(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s2", "disk-b", "/tmp/b.jpg")
        replicas.mark_storage_missing("s2")
        assert counter.independent_verified_count(media_id) == 1

    def test_corrupted_replica_does_not_count(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s2", "disk-b", "/tmp/b.jpg")
        replica = replicas.get(media_id, "s2", "/tmp/b.jpg")
        replicas.transition(replica, ReplicaState.CORRUPTED)
        assert counter.independent_verified_count(media_id) == 1

    def test_cloud_plus_disk_gives_two_copies(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "cloud1", "cloud1",
                               "/tmp/c.jpg")
        assert counter.independent_verified_count(media_id) == 2

    def test_three_partitions_one_disk_still_one(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        for i in range(3):
            self._verified_replica(db, replicas, counter, media_id, f"s{i}", "disk-a",
                                   f"/tmp/{i}.jpg")
        assert counter.independent_verified_count(media_id) == 1

    def test_two_disks_plus_partition_still_two(self, db, replicas, counter) -> None:
        media_id, _ = make_media(db)
        self._verified_replica(db, replicas, counter, media_id, "s1", "disk-a", "/tmp/a.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s2", "disk-a", "/tmp/b.jpg")
        self._verified_replica(db, replicas, counter, media_id, "s3", "disk-b", "/tmp/c.jpg")
        assert counter.independent_verified_count(media_id) == 2

    def test_no_replicas_means_no_copies(self, db, counter) -> None:
        media_id, _ = make_media(db)
        assert counter.independent_verified_count(media_id) == 0
        assert not counter.has_two_independent_copies(media_id)
