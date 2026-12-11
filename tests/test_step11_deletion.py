"""Step 11: deletion eligibility, confirmation, and source deletion."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.deletion import (
    ConfirmationRequired,
    DeletionStatus,
    DeletionWorkflow,
    EligibilityCalculator,
    EligibilityStatus,
)
from pam.jobs import JobScheduler, Priority
from pam.media import MediaService, hash_file
from pam.replication import LocalReplicator, ReplicaRepository, ReplicaState
from pam.storage.local import StorageRegistry


@pytest.fixture
def registry(db) -> StorageRegistry:
    return StorageRegistry(db.connect())


@pytest.fixture
def calculator(db) -> EligibilityCalculator:
    return EligibilityCalculator(db.connect())


@pytest.fixture
def workflow(db, calculator) -> DeletionWorkflow:
    return DeletionWorkflow(db.connect(), calculator=calculator)


def register_space(
    registry: StorageRegistry,
    storage_id: str,
    path: Path,
    device: str = "disk-a",
    storage_type: str = "local",
    available: bool = True,
    verified: bool = True,
) -> None:
    conn = registry.connection
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,?,1,?)",
        (
            storage_id,
            storage_id,
            storage_type,
            device,
            str(path),
            1 if available else 0,
            1 if verified else 0,
        ),
    )
    conn.commit()


def make_media(db, path: Path, content: bytes = b"a photo"):
    """Register a file as a logical media item, hashing what is on disk."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(path, digest)
    return media


def replicate_to(db, registry, media, source: Path, spaces: list[tuple[str, Path, str]]):
    """Replicate a media item to the given (id, path, device) spaces."""
    replicator = LocalReplicator(db.connect(), registry=registry)
    for storage_id, path, device in spaces:
        path.mkdir(parents=True, exist_ok=True)
        register_space(registry, storage_id, path, device)
    batch = replicator.replicate(media, source_path=source, spaces=[
        registry.get(storage_id) for storage_id, _p, _d in spaces
    ])
    return batch


class TestEligibilityBasics:
    def test_no_copies_is_not_eligible(
        self, calculator: EligibilityCalculator, db, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.status is EligibilityStatus.INSUFFICIENT_COPIES

    def test_one_copy_is_not_eligible(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(db, registry, media, source, [("s1", tmp_path / "d1", "disk-a")])

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.independent_verified_count == 1

    def test_two_copies_on_two_disks_is_eligible(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        result = calculator.evaluate(media.media_id)
        assert result.is_eligible
        assert result.status is EligibilityStatus.ELIGIBLE
        assert result.independent_verified_count == 2

    def test_two_partitions_of_one_disk_are_not_independent(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        """The rule the whole archive depends on."""
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "p1", "same-disk"), ("s2", tmp_path / "p2", "same-disk")],
        )

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.status is EligibilityStatus.NOT_INDEPENDENT

    def test_an_unverified_copy_does_not_count(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        # Downgrade one replica to copied_unverified.
        replicas = ReplicaRepository(db.connect())
        for replica in replicas.list_for_media(media.media_id):
            if replica.storage_id == "s2":
                replicas.transition(replica, ReplicaState.CORRUPTED)

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.independent_verified_count == 1

    def test_an_unavailable_space_does_not_count(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        registry.set_available("s2", False)

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.independent_verified_count == 1

    def test_a_cloud_space_is_independent_of_a_local_disk(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        """One local disk plus one verified cloud space satisfies the rule."""
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)

        local = tmp_path / "d1"
        local.mkdir()
        register_space(registry, "s1", local, "disk-a")
        register_space(registry, "cloud1", tmp_path / "cloud", "cloud-remote",
                       storage_type="cloud")

        replicas = ReplicaRepository(db.connect())
        replicas.create(
            media_id=media.media_id,
            storage_id="cloud1",
            replica_path=str(tmp_path / "cloud" / "a.jpg"),
            state=ReplicaState.VERIFIED,
        )
        LocalReplicator(db.connect(), registry=registry).replicate_to_space(
            media, registry.get("s1"), source_path=source
        )

        result = calculator.evaluate(media.media_id)
        assert result.is_eligible
        assert result.independent_verified_count == 2

    def test_an_unregistered_storage_space_does_not_count(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(db, registry, media, source, [("s1", tmp_path / "d1", "disk-a")])

        # Remove the space from the registry entirely.
        registry.unregister("s1")

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.independent_verified_count == 0


class TestSkippedItems:
    def test_a_skipped_item_is_never_a_candidate(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        db.connect().execute(
            "INSERT INTO ingestion_sources (source_id, source_path, source_type) "
            "VALUES ('src1', ?, 'directory')",
            (str(tmp_path),),
        )
        db.connect().execute(
            "INSERT INTO ingestion_items (source_id, media_id, file_path, "
            "inclusion_state) VALUES ('src1', ?, ?, 'skip')",
            (media.media_id, str(source)),
        )
        db.connect().commit()

        result = calculator.evaluate(media.media_id)
        assert result.status is EligibilityStatus.SKIPPED
        assert not result.is_eligible

    def test_a_skipped_item_is_absent_from_the_candidate_list(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        db.connect().execute(
            "INSERT INTO ingestion_sources (source_id, source_path, source_type) "
            "VALUES ('src1', ?, 'directory')",
            (str(tmp_path),),
        )
        db.connect().execute(
            "INSERT INTO ingestion_items (source_id, media_id, file_path, "
            "inclusion_state) VALUES ('src1', ?, ?, 'skip')",
            (media.media_id, str(source)),
        )
        db.connect().commit()

        assert calculator.candidates() == []

    def test_a_pending_item_is_never_a_candidate(
        self, calculator: EligibilityCalculator, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        db.connect().execute(
            "INSERT INTO ingestion_sources (source_id, source_path, source_type) "
            "VALUES ('src1', ?, 'directory')",
            (str(tmp_path),),
        )
        db.connect().execute(
            "INSERT INTO ingestion_items (source_id, media_id, file_path, "
            "inclusion_state) VALUES ('src1', ?, ?, 'pending')",
            (media.media_id, str(source)),
        )
        db.connect().commit()

        assert calculator.candidates() == []


class TestCandidateList:
    def test_an_eligible_source_is_presented(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        candidates = workflow.candidates()
        assert len(candidates) == 1
        assert candidates[0].source_path == str(source)
        assert candidates[0].independent_verified_count == 2

    def test_the_report_explains_every_item(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        report = workflow.report()
        reasons = report.reasons()
        assert media.media_id in reasons
        assert "independent" in reasons[media.media_id]

    def test_presenting_candidates_deletes_nothing(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        workflow.candidates()
        assert source.exists()

    def test_an_archive_copy_is_not_offered_as_a_source(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        """A managed replica must never be deleted as an original."""
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        # Add the archive copy as an extra source reference.
        archive_copy = tmp_path / "d1" / "PAM" / "Media" / "Image" / "a.jpg"
        db.connect().execute(
            "UPDATE logical_media SET original_source_path = ? WHERE media_id = ?",
            (f"{source}\n{archive_copy}", media.media_id),
        )
        db.connect().commit()

        candidates = workflow.candidates()
        paths = [c.source_path for c in candidates]
        assert str(source) in paths
        assert str(archive_copy) not in paths


class TestConfirmation:
    def test_deletion_without_confirmation_is_refused(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        with pytest.raises(ConfirmationRequired):
            workflow.delete(confirmed=False)
        assert source.exists()

    def test_the_confirmation_text_names_the_file(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        text = workflow.request_confirmation()
        assert str(source) in text
        assert "verified" in text

    def test_the_confirmation_text_says_when_there_is_nothing_to_do(
        self, workflow: DeletionWorkflow
    ) -> None:
        assert "no source files" in workflow.request_confirmation()


class TestDeletion:
    def test_a_confirmed_source_is_deleted(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        outcome = workflow.delete(confirmed=True)
        assert outcome.deleted_count == 1
        assert outcome.succeeded
        assert not source.exists()

    def test_the_verified_copies_survive_the_deletion(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        """The whole point: the archive keeps the content."""
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        outcome = workflow.delete(confirmed=True)
        assert outcome.deleted_count == 1
        assert not source.exists()

        replicas = ReplicaRepository(db.connect())
        assert replicas.count_verified(media.media_id) == 2
        for replica in replicas.list_for_media(media.media_id):
            assert Path(replica.replica_path).exists()

    def test_a_tombstone_is_written(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        workflow.delete(confirmed=True, reason="testing")

        tombstones = workflow.tombstones(media.media_id)
        assert len(tombstones) == 1
        tombstone = tombstones[0]
        assert tombstone["media_id"] == media.media_id
        assert tombstone["content_hash"] == media.content_hash
        assert tombstone["reason"] == "testing"
        assert tombstone["deleted_at"]

    def test_the_tombstone_records_the_filename_and_path(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        workflow.delete(confirmed=True)
        tombstone = workflow.tombstones(media.media_id)[0]
        assert tombstone["original_filename"] == "a.jpg"
        assert tombstone["original_source_path"] == str(source)

    def test_the_deleted_path_is_dropped_from_the_source_list(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        workflow.delete(confirmed=True)

        row = db.connect().execute(
            "SELECT original_source_path FROM logical_media WHERE media_id = ?",
            (media.media_id,),
        ).fetchone()
        assert not row["original_source_path"]

    def test_the_media_item_still_exists_after_the_deletion(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        workflow.delete(confirmed=True)

        row = db.connect().execute(
            "SELECT COUNT(*) AS n FROM logical_media WHERE media_id = ?",
            (media.media_id,),
        ).fetchone()
        assert row["n"] == 1

    def test_eligibility_is_rechecked_at_the_moment_of_deletion(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        """A disk unplugged after the review must stop the deletion."""
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        candidates = workflow.candidates()
        assert candidates

        # The user reviews the list, then a disk goes away.
        registry.set_available("s2", False)

        outcome = workflow.delete(candidates=candidates, confirmed=True)
        assert outcome.deleted_count == 0
        assert outcome.results[0].status is DeletionStatus.NOT_ELIGIBLE
        assert source.exists()

    def test_an_already_missing_source_is_reported(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        candidates = workflow.candidates()
        source.unlink()

        outcome = workflow.delete(candidates=candidates, confirmed=True)
        assert outcome.results[0].status is DeletionStatus.ALREADY_GONE

    def test_a_failed_deletion_is_reported_explicitly(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        candidates = workflow.candidates()
        # Replace the file with a directory so the unlink fails.
        source.unlink()
        source.mkdir()

        outcome = workflow.delete(candidates=candidates, confirmed=True)
        assert outcome.failed_count == 1
        assert not outcome.succeeded
        assert outcome.errors

    def test_no_tombstone_is_written_for_a_failed_deletion(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        candidates = workflow.candidates()
        source.unlink()
        source.mkdir()

        workflow.delete(candidates=candidates, confirmed=True)
        assert workflow.tombstones(media.media_id) == []

    def test_the_outcome_summary_is_readable(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        outcome = workflow.delete(confirmed=True)
        assert "Deletion:" in outcome.summary()


class TestDeletionJobs:
    def test_jobs_are_created_for_the_candidates(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        job_ids = workflow.create_deletion_jobs()
        assert len(job_ids) == 1

    def test_deletion_jobs_are_high_priority(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        source = tmp_path / "a.jpg"
        source.write_bytes(b"data")
        media = make_media(db, source)
        replicate_to(
            db, registry, media, source,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        workflow.create_deletion_jobs()
        scheduler = JobScheduler(db.connect())
        parents = scheduler.list_jobs(job_type="delete_source_batch")
        assert len(parents) == 1
        children = scheduler.list_children(parents[0].job_id)
        assert children[0].priority is Priority.HIGH

    def test_no_jobs_without_candidates(
        self, workflow: DeletionWorkflow
    ) -> None:
        assert workflow.create_deletion_jobs() == []


class TestSkippedItemsAreNeverTouched:
    def test_a_skipped_file_survives_a_deletion_run(
        self, workflow: DeletionWorkflow, db, registry, tmp_path: Path
    ) -> None:
        skipped = tmp_path / "skipped.jpg"
        skipped.write_bytes(b"not for the archive")
        accepted = tmp_path / "accepted.jpg"
        accepted.write_bytes(b"for the archive")

        skipped_media = make_media(db, skipped, b"not for the archive")
        accepted_media = make_media(db, accepted, b"for the archive")

        replicate_to(
            db, registry, accepted_media, accepted,
            [("s1", tmp_path / "d1", "disk-a"), ("s2", tmp_path / "d2", "disk-b")],
        )

        db.connect().execute(
            "INSERT INTO ingestion_sources (source_id, source_path, source_type) "
            "VALUES ('src1', ?, 'directory')",
            (str(tmp_path),),
        )
        db.connect().execute(
            "INSERT INTO ingestion_items (source_id, media_id, file_path, "
            "inclusion_state) VALUES ('src1', ?, ?, 'skip')",
            (skipped_media.media_id, str(skipped)),
        )
        db.connect().commit()

        outcome = workflow.delete(confirmed=True)
        assert outcome.deleted_count == 1
        assert skipped.exists()
        assert not accepted.exists()
