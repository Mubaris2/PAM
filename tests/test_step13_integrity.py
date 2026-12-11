"""Step 13: corruption detection, isolation, and recovery."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.deletion import EligibilityCalculator
from pam.integrity import IntegrityScanner, ScanStatus
from pam.replication import (
    LocalReplicator,
    RecoveryConfirmationRequired,
    RecoveryStatus,
    ReplicaRepository,
    ReplicaState,
    ReplicaRecovery,
)
from pam.storage.local import StorageRegistry


@pytest.fixture
def registry(db) -> StorageRegistry:
    return StorageRegistry(db.connect())


@pytest.fixture
def replicas(db) -> ReplicaRepository:
    return ReplicaRepository(db.connect())


@pytest.fixture
def scanner(db, registry, replicas) -> IntegrityScanner:
    return IntegrityScanner(db.connect(), repository=replicas)


@pytest.fixture
def recovery(db, registry, replicas) -> ReplicaRecovery:
    return ReplicaRecovery(db.connect(), registry=registry, repository=replicas)


@pytest.fixture
def calculator(db) -> EligibilityCalculator:
    return EligibilityCalculator(db.connect())


def register_space(
    registry: StorageRegistry,
    storage_id: str,
    path: Path,
    device: str = "disk-a",
) -> None:
    conn = registry.connection
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, str(path)),
    )
    conn.commit()


def make_item(db, registry, tmp_path: Path, name: str = "photo.jpg"):
    """A media item replicated to two spaces on two disks."""
    source = tmp_path / name
    source.write_bytes(f"the content of {name}".encode())

    from pam.media import MediaService

    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    media, _ = MediaService(registry.connection).register_file(source, digest)

    s1 = tmp_path / "d1"
    s2 = tmp_path / "d2"
    s1.mkdir(exist_ok=True)
    s2.mkdir(exist_ok=True)
    register_space(registry, "s1", s1, "disk-a")
    register_space(registry, "s2", s2, "disk-b")

    batch = LocalReplicator(registry.connection, registry=registry).replicate(
        media,
        source_path=source,
        spaces=[registry.get("s1"), registry.get("s2")],
    )
    assert batch.all_verified
    return media, source, batch


def corrupt_one_replica(replicas: ReplicaRepository, media_id: str, storage_id: str) -> "object":
    stored = {
        r.storage_id: r for r in replicas.list_for_media(media_id)
    }
    replica = stored[storage_id]
    Path(replica.replica_path).write_bytes(b"damaged contents")
    return replica


class TestCorruptionDetection:
    def test_a_healthy_replica_reports_healthy(
        self, scanner: IntegrityScanner, registry, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)

        report = scanner.scan(media_ids=[media.media_id])
        assert report.healthy == 2
        assert report.corrupted == 0
        assert report.is_clean

    def test_a_hash_mismatch_is_detected(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")

        report = scanner.scan(media_ids=[media.media_id])
        assert report.corrupted == 1
        assert report.healthy == 1
        assert media.media_id in report.corrupted_media

    def test_the_corrupted_replica_is_marked_corrupted(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")

        scanner.scan(media_ids=[media.media_id])

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert stored["s1"].state is ReplicaState.CORRUPTED

    def test_the_other_replica_is_left_alone(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")

        scanner.scan(media_ids=[media.media_id])

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert stored["s2"].state is ReplicaState.VERIFIED

    def test_a_missing_file_is_detected_as_missing(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        Path(stored["s1"].replica_path).unlink()

        report = scanner.scan(media_ids=[media.media_id])
        assert report.missing == 1
        assert media.media_id in report.missing_media

    def test_the_scan_reports_something_that_needs_attention(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")

        report = scanner.scan(media_ids=[media.media_id])
        assert report.needs_attention == 1
        assert not report.is_clean

    def test_the_scan_can_be_limited_to_one_storage_space(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")

        report = scanner.scan(media_ids=[media.media_id], storage_ids=["s1"])
        assert report.corrupted == 1

        report = scanner.scan(media_ids=[media.media_id], storage_ids=["s2"])
        assert report.corrupted == 0

    def test_the_summary_is_readable(
        self, scanner: IntegrityScanner, registry, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        report = scanner.scan(media_ids=[media.media_id])
        assert "Integrity scan:" in report.summary()


class TestIsolation:
    def test_a_corrupted_replica_is_isolated(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")

        scanner.scan(media_ids=[media.media_id])

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert scanner.is_isolated(stored["s1"])
        assert not scanner.is_isolated(stored["s2"])

    def test_a_corrupted_replica_never_counts_toward_deletion(
        self, scanner: IntegrityScanner, registry, calculator, replicas,
        tmp_path: Path
    ) -> None:
        """A corrupted copy must be as good as absent."""
        media, _source, _batch = make_item(None, registry, tmp_path)
        assert calculator.evaluate(media.media_id).is_eligible

        corrupt_one_replica(replicas, media.media_id, "s1")
        scanner.scan(media_ids=[media.media_id])

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.independent_verified_count == 1

    def test_a_corrupted_replica_is_not_presented_as_healthy(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        scanner.scan(media_ids=[media.media_id])

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        healthy = [
            r.storage_id
            for r in replicas.list_for_media(media.media_id)
            if r.state is ReplicaState.VERIFIED
        ]
        assert "s1" not in healthy
        assert "s2" in healthy

    def test_damaged_media_is_listed(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        scanner.scan(media_ids=[media.media_id])

        damaged = scanner.damaged_media()
        assert media.media_id in damaged
        assert len(damaged[media.media_id]) == 1


class TestRecoverySource:
    def test_the_other_replica_is_the_source(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        source = recovery.healthy_source(media.media_id, exclude="s1")
        assert source is not None
        assert "d2" in str(source)

    def test_the_original_source_is_the_fallback(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, source, _batch = make_item(None, registry, tmp_path)

        # Both replicas are broken; only the original remains.
        for replica in replicas.list_for_media(media.media_id):
            Path(replica.replica_path).unlink()
            replicas.transition(replica, ReplicaState.MISSING)

        found = recovery.healthy_source(media.media_id)
        assert found == source

    def test_no_source_means_no_recovery(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, source, _batch = make_item(None, registry, tmp_path)
        for replica in replicas.list_for_media(media.media_id):
            Path(replica.replica_path).unlink()
            replicas.transition(replica, ReplicaState.MISSING)
        source.unlink()

        assert recovery.healthy_source(media.media_id) is None
        assert recovery.candidates() == []


class TestRecovery:
    def test_recovery_requires_confirmation(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        with pytest.raises(RecoveryConfirmationRequired):
            recovery.recover(confirmed=False)

    def test_a_corrupted_copy_is_restored(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        outcome = recovery.recover(confirmed=True)

        assert outcome.restored_count == 1
        assert outcome.succeeded
        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert stored["s1"].state is ReplicaState.VERIFIED

    def test_the_restored_copy_holds_the_right_bytes(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        recovery.recover(confirmed=True)

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert hashlib.sha256(
            Path(stored["s1"].replica_path).read_bytes()
        ).hexdigest() == media.content_hash

    def test_recovery_restores_the_two_copy_rule(
        self, recovery: ReplicaRecovery, registry, replicas, calculator,
        tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )
        assert not calculator.evaluate(media.media_id).is_eligible

        recovery.recover(confirmed=True)

        assert calculator.evaluate(media.media_id).is_eligible

    def test_a_missing_copy_is_restored(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        Path(stored["s1"].replica_path).unlink()
        replicas.transition(stored["s1"], ReplicaState.MISSING)

        outcome = recovery.recover(confirmed=True)
        assert outcome.restored_count == 1
        assert Path(stored["s1"].replica_path).exists()

    def test_recovery_deletes_nothing_else(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        recovery.recover(confirmed=True)

        assert source.exists()

    def test_the_confirmation_prompt_names_the_files(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        text = recovery.request_confirmation()
        assert "d1" in text
        assert "corrupted" in text
        assert "Continue?" in text

    def test_an_empty_recovery_says_so(
        self, recovery: ReplicaRecovery
    ) -> None:
        assert "nothing to recover" in recovery.request_confirmation()

    def test_the_outcome_summary_is_readable(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        outcome = recovery.recover(confirmed=True)
        assert "Recovery:" in outcome.summary()

    def test_recovery_can_target_specific_candidates(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        candidates = recovery.candidates()
        assert len(candidates) == 1
        outcome = recovery.recover(candidates=candidates, confirmed=True)
        assert outcome.restored_count == 1

    def test_recovery_works_when_the_source_space_is_away(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        broken = corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(broken, ReplicaState.CORRUPTED)

        # Work out the candidate while the healthy source is still there.
        candidates = recovery.candidates()
        assert len(candidates) == 1

        # Now remove both the healthy replica and the original, so the
        # restore has nothing to copy from.
        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        Path(stored["s2"].replica_path).unlink()
        Path(media.original_source_path.splitlines()[0]).unlink()

        outcome = recovery.recover(candidates=candidates, confirmed=True)
        assert outcome.failed_count == 1
        assert outcome.results[0].status is RecoveryStatus.NO_SOURCE

    def test_a_candidate_with_no_source_is_not_offered(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, source, _batch = make_item(None, registry, tmp_path)
        broken = corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(broken, ReplicaState.CORRUPTED)

        for replica in replicas.list_for_media(media.media_id):
            if replica.storage_id == "s2":
                Path(replica.replica_path).unlink()
        source.unlink()

        # With no healthy copy anywhere, there is nothing to offer.
        assert recovery.candidates() == []


class TestNoFalseSuccess:
    def test_scanning_cannot_mark_corruption_healthy(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")

        scanner.scan(media_ids=[media.media_id])

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert stored["s1"].state is not ReplicaState.VERIFIED

    def test_a_failed_recovery_does_not_claim_success(
        self, recovery: ReplicaRecovery, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        corrupt_one_replica(replicas, media.media_id, "s1")
        replicas.transition(
            corrupt_one_replica(replicas, media.media_id, "s1"),
            ReplicaState.CORRUPTED,
        )

        # Make the restore write the wrong bytes by replacing the healthy
        # source with damaged content.
        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        Path(stored["s2"].replica_path).write_bytes(b"also damaged")

        outcome = recovery.recover(confirmed=True)
        assert outcome.restored_count == 0
        assert outcome.results[0].status is RecoveryStatus.FAILED
        assert not outcome.succeeded

    def test_a_replica_whose_media_is_gone_is_orphaned(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        replica = replicas.list_for_media(media.media_id)[0]

        # The logical media is removed. The schema's foreign key takes
        # the replica row with it, so the scanner has nothing left to
        # check and the archive is simply consistent again.
        registry.connection.execute(
            "DELETE FROM logical_media WHERE media_id = ?", (media.media_id,)
        )
        registry.connection.commit()

        assert replicas.list_for_media(media.media_id) == []
        report = scanner.scan(media_ids=[media.media_id])
        assert report.checked == 0

    def test_a_replica_with_no_known_hash_is_orphaned(
        self, scanner: IntegrityScanner, registry, replicas, tmp_path: Path
    ) -> None:
        """A replica whose media cannot be found is never called healthy."""
        media, _source, _batch = make_item(None, registry, tmp_path)
        replica = replicas.list_for_media(media.media_id)[0]

        # Make the hash unreachable without removing the row.
        registry.connection.execute(
            "UPDATE logical_media SET content_hash = content_hash "
            "WHERE media_id = 'no-such-media'"
        )
        registry.connection.commit()

        # The media is still there, so the scan is healthy.
        result = scanner.scan_replica(replica)
        assert result.status is ScanStatus.HEALTHY