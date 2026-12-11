"""Step 8: conservative crash recovery and reconciliation."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.jobs import (
    Checkpoint,
    JobScheduler,
    JobState,
    Priority,
)
from pam.jobs.reconciliation import (
    Reconciler,
    ReconciliationReport,
    RecoveryAction,
    VerificationOutcome,
)
from pam.jobs.recovery import RecoveryError, RecoveryManager, RecoveryOutcome


@pytest.fixture
def scheduler(db) -> JobScheduler:
    return JobScheduler(db.connect(), connection_factory=db.thread_connect)


@pytest.fixture
def reconciler(db) -> Reconciler:
    return Reconciler(db.connect())


@pytest.fixture
def manager(scheduler, reconciler) -> RecoveryManager:
    return RecoveryManager(scheduler, reconciler=reconciler)


def digest_of(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def make_copy_job(scheduler, destination: Path, content: bytes, **extra):
    """A copy job pointing at a destination, as a real copy job would."""
    config = {
        "destination": str(destination),
        "expected_hash": digest_of(content),
    }
    config.update(extra)
    job = scheduler.create_job("copy_file", config, priority=Priority.HIGH)
    scheduler.transition(job.job_id, JobState.RUNNING)
    # Return the refreshed job: the state change is written by the
    # scheduler, so the object handed back by create_job is stale.
    refreshed = scheduler.get(job.job_id)
    assert refreshed is not None
    return refreshed


class TestFileChecks:
    def test_missing_file_is_missing(self, reconciler: Reconciler, tmp_path: Path) -> None:
        check = reconciler.check_file(tmp_path / "gone.jpg")
        assert check.outcome is VerificationOutcome.MISSING
        assert not check.exists

    def test_existing_file_without_hash_is_unverified(
        self, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        target = tmp_path / "a.jpg"
        target.write_bytes(b"data")
        check = reconciler.check_file(target)
        assert check.outcome is VerificationOutcome.UNVERIFIED
        assert check.exists
        assert not check.is_complete

    def test_matching_file_is_verified(self, reconciler: Reconciler, tmp_path: Path) -> None:
        target = tmp_path / "a.jpg"
        target.write_bytes(b"data")
        check = reconciler.check_file(target, digest_of(b"data"))
        assert check.outcome is VerificationOutcome.VERIFIED
        assert check.is_complete
        assert check.actual_hash == digest_of(b"data")

    def test_differing_file_is_corrupted(
        self, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        target = tmp_path / "a.jpg"
        target.write_bytes(b"other")
        check = reconciler.check_file(target, digest_of(b"data"))
        assert check.outcome is VerificationOutcome.CORRUPTED
        assert check.exists
        assert not check.is_complete

    def test_directory_is_corrupted(self, reconciler: Reconciler, tmp_path: Path) -> None:
        check = reconciler.check_file(tmp_path, digest_of(b"data"))
        assert check.outcome is VerificationOutcome.CORRUPTED

    def test_corrupt_and_missing_are_safe_to_retry(
        self, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        target = tmp_path / "a.jpg"
        target.write_bytes(b"other")
        assert reconciler.check_file(target, digest_of(b"data")).is_safe_to_retry
        assert reconciler.check_file(tmp_path / "gone.jpg").is_safe_to_retry


class TestJobClassification:
    def test_delete_is_destructive(self) -> None:
        assert Reconciler.is_destructive("delete_source")

    def test_deletion_is_destructive(self) -> None:
        assert Reconciler.is_destructive("deletion")

    def test_copy_is_not_destructive(self) -> None:
        assert not Reconciler.is_destructive("copy_file")

    def test_ingest_is_not_destructive(self) -> None:
        assert not Reconciler.is_destructive("ingest_files")

    def test_replicate_is_a_copy(self) -> None:
        assert Reconciler.is_copy("replicate_file")

    def test_copy_is_a_copy(self) -> None:
        assert Reconciler.is_copy("copy_file")


class TestReconcileJob:
    def test_completed_copy_is_marked_succeeded(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        content = b"the original bytes"
        target = tmp_path / "copy.jpg"
        target.write_bytes(content)
        job = make_copy_job(scheduler, target, content)

        action, reasons, checks = reconciler.reconcile_job(job)
        assert action is RecoveryAction.MARK_SUCCEEDED
        assert reasons
        assert checks and checks[0].is_complete

    def test_incomplete_copy_is_resumable(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        """A copy that never landed can be redone safely."""
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")

        action, reasons, checks = reconciler.reconcile_job(job)
        assert action is RecoveryAction.RESUME
        assert checks[0].outcome is VerificationOutcome.MISSING

    def test_half_written_copy_is_resumable(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        """A truncated copy is not treated as done."""
        target = tmp_path / "copy.jpg"
        target.write_bytes(b"half")
        job = make_copy_job(scheduler, target, b"the original bytes")

        action, reasons, checks = reconciler.reconcile_job(job)
        assert action is RecoveryAction.RESUME
        assert checks[0].outcome is VerificationOutcome.CORRUPTED

    def test_copy_without_a_destination_needs_review(
        self, scheduler: JobScheduler, reconciler: Reconciler
    ) -> None:
        job = scheduler.create_job("copy_file", {})
        scheduler.transition(job.job_id, JobState.RUNNING)
        refreshed = scheduler.get(job.job_id)
        action, reasons, _ = reconciler.reconcile_job(refreshed)
        assert action is RecoveryAction.NEEDS_REVIEW

    def test_destructive_job_is_never_replayed(
        self, scheduler: JobScheduler, reconciler: Reconciler
    ) -> None:
        job = scheduler.create_job("delete_source", {"media_id": "media-1"})
        scheduler.transition(job.job_id, JobState.RUNNING)
        refreshed = scheduler.get(job.job_id)
        action, reasons, _ = reconciler.reconcile_job(refreshed)
        assert action is RecoveryAction.NEEDS_REVIEW
        assert any("not replayed" in r for r in reasons)

    def test_finished_deletion_is_confirmed(
        self, scheduler: JobScheduler, reconciler: Reconciler, db
    ) -> None:
        db.connect().execute(
            "INSERT INTO tombstones (media_id, content_hash, reason) "
            "VALUES (?,?,?)",
            ("media-1", "abc123", "user requested"),
        )
        db.connect().commit()
        job = scheduler.create_job("delete_source", {"media_id": "media-1"})
        scheduler.transition(job.job_id, JobState.RUNNING)
        refreshed = scheduler.get(job.job_id)
        action, reasons, _ = reconciler.reconcile_job(refreshed)
        assert action is RecoveryAction.MARK_SUCCEEDED

    def test_pending_job_is_left_alone(
        self, scheduler: JobScheduler, reconciler: Reconciler
    ) -> None:
        job = scheduler.create_job("copy_file", {})
        action, reasons, _ = reconciler.reconcile_job(job)
        assert action is RecoveryAction.LEAVE

    def test_succeeded_job_is_left_alone(
        self, scheduler: JobScheduler, reconciler: Reconciler
    ) -> None:
        job = scheduler.create_job("copy_file", {})
        scheduler.transition(job.job_id, JobState.RUNNING)
        scheduler.transition(job.job_id, JobState.SUCCEEDED)
        action, reasons, _ = reconciler.reconcile_job(job)
        assert action is RecoveryAction.LEAVE


class TestReconciliationReport:
    def test_report_lists_jobs(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        report = reconciler.reconcile()
        assert job.job_id in report.job_ids

    def test_report_collects_reasons(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        report = reconciler.reconcile()
        assert report.detail_for(job.job_id)

    def test_report_groups_by_action(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        content = b"done"
        target = tmp_path / "copy.jpg"
        target.write_bytes(content)
        make_copy_job(scheduler, target, content)
        make_copy_job(scheduler, tmp_path / "other.jpg", b"original")

        report = reconciler.reconcile()
        assert len(report.jobs_with(RecoveryAction.MARK_SUCCEEDED)) == 1
        assert len(report.jobs_with(RecoveryAction.RESUME)) == 1

    def test_report_is_clean_without_reviews(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        report = reconciler.reconcile()
        assert report.is_clean

    def test_summary_is_readable(
        self, scheduler: JobScheduler, reconciler: Reconciler, tmp_path: Path
    ) -> None:
        make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        assert "reconciled" in reconciler.reconcile().summary()


class TestRecovery:
    def test_completed_copy_becomes_succeeded(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        content = b"the original bytes"
        target = tmp_path / "copy.jpg"
        target.write_bytes(content)
        job = make_copy_job(scheduler, target, content)

        outcome = manager.recover()
        assert job.job_id in outcome.marked_succeeded
        assert scheduler.get(job.job_id).state is JobState.SUCCEEDED

    def test_incomplete_copy_is_requeued(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")

        outcome = manager.recover()
        assert job.job_id in outcome.resumed
        assert scheduler.get(job.job_id).state is not JobState.RUNNING

    def test_destructive_job_is_marked_for_review(
        self, scheduler: JobScheduler, manager: RecoveryManager
    ) -> None:
        job = scheduler.create_job("delete_source", {"media_id": "media-1"})
        scheduler.transition(job.job_id, JobState.RUNNING)

        outcome = manager.recover()
        assert job.job_id in outcome.marked_needs_review
        assert scheduler.get(job.job_id).state is JobState.NEEDS_REVIEW

    def test_review_reason_is_recorded(
        self, scheduler: JobScheduler, manager: RecoveryManager
    ) -> None:
        job = scheduler.create_job("delete_source", {"media_id": "media-1"})
        scheduler.transition(job.job_id, JobState.RUNNING)
        manager.recover()
        events = scheduler.list_events(job.job_id)
        assert any(e.event_type == "needs_review" for e in events)

    def test_no_false_success_for_a_half_written_copy(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        """The heart of the rule: a partial copy is never 'succeeded'."""
        target = tmp_path / "copy.jpg"
        target.write_bytes(b"half")
        job = make_copy_job(scheduler, target, b"the original bytes")

        outcome = manager.recover()
        stored = scheduler.get(job.job_id)
        assert stored.state is not JobState.SUCCEEDED
        # It is safe to redo, because the source is intact, so it is
        # requeued rather than abandoned.
        assert job.job_id in outcome.resumed

    def test_no_false_success_when_the_file_is_absent(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        manager.recover()
        assert scheduler.get(job.job_id).state is not JobState.SUCCEEDED

    def test_never_marks_a_destructive_job_succeeded(
        self, scheduler: JobScheduler, manager: RecoveryManager
    ) -> None:
        job = scheduler.create_job("delete_source", {"media_id": "media-1"})
        scheduler.transition(job.job_id, JobState.RUNNING)
        outcome = manager.recover()
        assert job.job_id not in outcome.marked_succeeded

    def test_recovery_event_is_logged(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        manager.recover()
        events = scheduler.list_events(job.job_id)
        assert any(e.event_type == "recovered" for e in events)

    def test_outcome_summary_is_readable(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        assert "Recovery:" in manager.recover().summary()

    def test_dry_run_changes_nothing(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        report = manager.report()
        assert job.job_id in report.job_ids
        assert scheduler.get(job.job_id).state is JobState.RUNNING

    def test_interrupted_jobs_are_listed(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        assert [j.job_id for j in manager.interrupted_jobs()] == [job.job_id]

    def test_recovery_can_target_specific_jobs(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        first = make_copy_job(scheduler, tmp_path / "a.jpg", b"original")
        second = make_copy_job(scheduler, tmp_path / "b.jpg", b"original")

        outcome = manager.recover([first.job_id])
        assert first.job_id in outcome.changed_jobs
        assert second.job_id not in outcome.changed_jobs


class TestSimulatedCrash:
    """The scenario the spec describes, end to end."""

    def test_crash_during_copy_reconciles_correctly(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        """A copy that never finished is not claimed to have finished."""
        content = b"a photo's worth of bytes"
        target = tmp_path / "copy.jpg"
        # The crash happened partway through: the file exists but is short.
        target.write_bytes(content[:5])

        job = make_copy_job(scheduler, target, content)
        scheduler.save_checkpoint(
            job.job_id,
            {"raw": Checkpoint().advance(cursor="copy.jpg", processed=0).to_json()},
        )

        outcome = manager.recover()

        stored = scheduler.get(job.job_id)
        assert stored.state is not JobState.SUCCEEDED
        assert job.job_id in outcome.resumed
        assert job.job_id not in outcome.marked_needs_review

    def test_crash_after_a_complete_copy_is_confirmed(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        """A copy that did finish before the crash is confirmed, not redone."""
        content = b"a photo's worth of bytes"
        target = tmp_path / "copy.jpg"
        target.write_bytes(content)

        job = make_copy_job(scheduler, target, content)
        outcome = manager.recover()

        assert job.job_id in outcome.marked_succeeded
        assert scheduler.get(job.job_id).state is JobState.SUCCEEDED

    def test_crash_during_deletion_needs_review(
        self, scheduler: JobScheduler, manager: RecoveryManager
    ) -> None:
        """An interrupted deletion is never replayed behind the user's back."""
        job = scheduler.create_job("delete_source", {"media_id": "media-1"})
        scheduler.transition(job.job_id, JobState.RUNNING)

        outcome = manager.recover()

        assert job.job_id in outcome.marked_needs_review
        assert scheduler.get(job.job_id).state is JobState.NEEDS_REVIEW
        assert job.job_id not in outcome.marked_succeeded

    def test_recovery_does_not_claim_success_for_any_job(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        """Across a mixed set of jobs, nothing is wrongly called a success."""
        done_content = b"finished"
        done = tmp_path / "done.jpg"
        done.write_bytes(done_content)
        make_copy_job(scheduler, done, done_content)

        partial = tmp_path / "partial.jpg"
        partial.write_bytes(b"par")
        make_copy_job(scheduler, partial, b"the whole thing")

        make_copy_job(scheduler, tmp_path / "never.jpg", b"original")

        delete_job = scheduler.create_job("delete_source", {"media_id": "media-9"})
        scheduler.transition(delete_job.job_id, JobState.RUNNING)

        outcome = manager.recover()

        assert len(outcome.marked_succeeded) == 1
        assert len(outcome.marked_needs_review) == 1
        assert len(outcome.resumed) == 2
        for job_id in outcome.marked_succeeded:
            assert scheduler.get(job_id).state is JobState.SUCCEEDED
        for job_id in outcome.marked_needs_review:
            assert scheduler.get(job_id).state is JobState.NEEDS_REVIEW

    def test_recovery_is_reported_explicitly(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        """The results are reported, not just applied."""
        make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        outcome = manager.recover()
        assert outcome.report.job_ids
        assert outcome.report.detail_for(outcome.report.job_ids[0])
        assert "Recovery:" in outcome.summary()


class TestRecoveryWithCheckpoint:
    def test_checkpoint_survives_recovery(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        """A requeued job keeps the record of how far it got."""
        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        scheduler.save_checkpoint(
            job.job_id,
            {"raw": Checkpoint().advance(cursor="file-2", processed=2).to_json()},
        )
        manager.recover()
        restored = Checkpoint.from_json(
            scheduler.get(job.job_id).checkpoint_data["raw"]
        )
        assert restored.cursor == "file-2"
        assert restored.processed == 2

    def test_resumed_job_can_run_again(
        self, scheduler: JobScheduler, manager: RecoveryManager, tmp_path: Path
    ) -> None:
        """After recovery the job is runnable again, not stuck."""
        from pam.jobs import JobWorker

        job = make_copy_job(scheduler, tmp_path / "copy.jpg", b"original")
        manager.recover()

        recovered = scheduler.get(job.job_id)
        recovered.state = JobState.PENDING
        scheduler.connection.execute(
            "UPDATE jobs SET state = ? WHERE job_id = ?",
            (JobState.PENDING.value, job.job_id),
        )
        scheduler.connection.commit()

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, lambda ctx: "redone").result(timeout=10)
        assert scheduler.get(job.job_id).state is JobState.SUCCEEDED



