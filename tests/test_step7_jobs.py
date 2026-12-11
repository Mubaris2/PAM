"""Step 7: the persistent job system with priorities and checkpoints."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from pam.jobs import (
    Checkpoint,
    InvalidJobTransition,
    JobCancelled,
    JobContext,
    JobScheduler,
    JobState,
    JobWorker,
    Priority,
    assert_transition,
    can_transition,
    default_priority,
    worker_thread_limit,
)


@pytest.fixture
def scheduler(db) -> JobScheduler:
    """A scheduler that can be used from worker threads too.

    Each thread gets its own SQLite connection, because a connection
    belongs to the thread that made it.
    """
    return JobScheduler(db.connect(), connection_factory=db.thread_connect)


class TestPriority:
    def test_four_levels_exist(self) -> None:
        assert {p.value for p in Priority} == {"critical", "high", "normal", "low"}

    def test_critical_is_highest(self) -> None:
        assert Priority.CRITICAL.rank < Priority.HIGH.rank
        assert Priority.HIGH.rank < Priority.NORMAL.rank
        assert Priority.NORMAL.rank < Priority.LOW.rank

    def test_is_higher_than(self) -> None:
        assert Priority.CRITICAL.is_higher_than(Priority.LOW)
        assert not Priority.LOW.is_higher_than(Priority.CRITICAL)

    def test_recovery_is_critical(self) -> None:
        assert default_priority("recovery") is Priority.CRITICAL
        assert default_priority("consistency_check") is Priority.CRITICAL

    def test_ingestion_is_high(self) -> None:
        assert default_priority("ingest") is Priority.HIGH
        assert default_priority("replicate") is Priority.HIGH
        assert default_priority("delete") is Priority.HIGH

    def test_metadata_is_normal(self) -> None:
        assert default_priority("metadata_extract") is Priority.NORMAL
        assert default_priority("catalogue_generate") is Priority.NORMAL

    def test_thumbnails_are_low(self) -> None:
        assert default_priority("thumbnail_generate") is Priority.LOW
        assert default_priority("index_build") is Priority.LOW

    def test_unknown_type_defaults_to_normal(self) -> None:
        assert default_priority("something_else") is Priority.NORMAL


class TestWorkerLimit:
    def test_limit_is_about_seventy_percent(self) -> None:
        import os

        expected = max(1, int((os.cpu_count() or 1) * 0.70))
        assert worker_thread_limit() == expected

    def test_override_wins(self) -> None:
        assert worker_thread_limit(4) == 4

    def test_override_is_at_least_one(self) -> None:
        assert worker_thread_limit(0) == 1
        assert worker_thread_limit(-5) == 1

    def test_limit_is_at_least_one(self) -> None:
        assert worker_thread_limit(None, fraction=0.01) >= 1

    def test_fraction_is_respected(self) -> None:
        import os

        available = os.cpu_count() or 1
        assert worker_thread_limit(None, fraction=0.5) == max(1, int(available * 0.5))


class TestJobStateMachine:
    def test_pending_can_start(self) -> None:
        assert can_transition(JobState.PENDING, JobState.RUNNING)

    def test_running_can_succeed(self) -> None:
        assert can_transition(JobState.RUNNING, JobState.SUCCEEDED)

    def test_running_can_fail(self) -> None:
        assert can_transition(JobState.RUNNING, JobState.FAILED)

    def test_running_can_need_review(self) -> None:
        assert can_transition(JobState.RUNNING, JobState.NEEDS_REVIEW)

    def test_succeeded_is_terminal(self) -> None:
        assert not can_transition(JobState.SUCCEEDED, JobState.RUNNING)

    def test_cancelled_is_terminal(self) -> None:
        assert not can_transition(JobState.CANCELLED, JobState.RUNNING)

    def test_pending_cannot_succeed_directly(self) -> None:
        assert not can_transition(JobState.PENDING, JobState.SUCCEEDED)

    def test_assert_transition_raises(self) -> None:
        with pytest.raises(InvalidJobTransition):
            assert_transition(JobState.PENDING, JobState.SUCCEEDED)


class TestScheduler:
    def test_job_is_created_pending(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files", {"dir": "/x"})
        assert job.state is JobState.PENDING
        assert job.job_config == {"dir": "/x"}

    def test_job_id_is_unique(self, scheduler: JobScheduler) -> None:
        a = scheduler.create_job("ingest_files")
        b = scheduler.create_job("ingest_files")
        assert a.job_id != b.job_id

    def test_priority_defaults_from_type(self, scheduler: JobScheduler) -> None:
        assert scheduler.create_job("ingest_files").priority is Priority.HIGH

    def test_priority_can_be_given(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files", priority=Priority.LOW)
        assert job.priority is Priority.LOW

    def test_job_is_stored_in_the_database(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        assert scheduler.get(job.job_id).job_id == job.job_id

    def test_missing_job_is_none(self, scheduler: JobScheduler) -> None:
        assert scheduler.get("no-such-job") is None

    def test_child_job_is_created(self, scheduler: JobScheduler) -> None:
        parent = scheduler.create_job("ingest_batch")
        child = scheduler.create_child(parent.job_id, "ingest_file")
        assert child.parent_job_id == parent.job_id

    def test_child_inherits_parent_priority(self, scheduler: JobScheduler) -> None:
        parent = scheduler.create_job("ingest_batch", priority=Priority.CRITICAL)
        child = scheduler.create_child(parent.job_id, "ingest_file")
        assert child.priority is Priority.CRITICAL

    def test_child_can_override_priority(self, scheduler: JobScheduler) -> None:
        parent = scheduler.create_job("ingest_batch", priority=Priority.CRITICAL)
        child = scheduler.create_child(
            parent.job_id, "ingest_file", priority=Priority.LOW
        )
        assert child.priority is Priority.LOW

    def test_child_of_missing_parent_raises(self, scheduler: JobScheduler) -> None:
        with pytest.raises(LookupError):
            scheduler.create_child("no-such-parent", "ingest_file")

    def test_children_are_listed(self, scheduler: JobScheduler) -> None:
        parent = scheduler.create_job("ingest_batch")
        scheduler.create_child(parent.job_id, "ingest_file")
        scheduler.create_child(parent.job_id, "ingest_file")
        assert len(scheduler.list_children(parent.job_id)) == 2

    def test_transition_moves_the_job(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        moved = scheduler.transition(job.job_id, JobState.RUNNING)
        assert moved.state is JobState.RUNNING

    def test_illegal_transition_raises(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        with pytest.raises(InvalidJobTransition):
            scheduler.transition(job.job_id, JobState.SUCCEEDED)

    def test_rejected_transition_leaves_the_row_alone(
        self, scheduler: JobScheduler
    ) -> None:
        job = scheduler.create_job("ingest_files")
        with pytest.raises(InvalidJobTransition):
            scheduler.transition(job.job_id, JobState.SUCCEEDED)
        assert scheduler.get(job.job_id).state is JobState.PENDING

    def test_running_sets_started_at(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        moved = scheduler.transition(job.job_id, JobState.RUNNING)
        assert moved.started_at is not None

    def test_running_counts_the_attempt(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        moved = scheduler.transition(job.job_id, JobState.RUNNING)
        assert moved.attempt_count == 1

    def test_succeeded_sets_finished_at(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        scheduler.transition(job.job_id, JobState.RUNNING)
        moved = scheduler.transition(job.job_id, JobState.SUCCEEDED)
        assert moved.finished_at is not None

    def test_failure_records_the_message(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        scheduler.transition(job.job_id, JobState.RUNNING)
        moved = scheduler.transition(
            job.job_id, JobState.FAILED, error_message="disk full"
        )
        assert moved.error_message == "disk full"

    def test_progress_is_recorded(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files", total=10)
        moved = scheduler.update_progress(job.job_id, 4)
        assert moved.progress.current == 4
        assert moved.progress.total == 10

    def test_checkpoint_is_saved(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        scheduler.save_checkpoint(job.job_id, {"raw": '{"cursor": "file-3"}'})
        assert scheduler.get(job.job_id).checkpoint_data["raw"] == '{"cursor": "file-3"}'

    def test_config_is_stored(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files", {"dir": "/photos"})
        assert scheduler.get(job.job_id).job_config["dir"] == "/photos"

    def test_events_are_recorded(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        scheduler.transition(job.job_id, JobState.RUNNING)
        events = scheduler.list_events(job.job_id)
        assert events
        assert any(e.event_type == "state_changed" for e in events)

    def test_priority_change_is_logged(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        scheduler.set_priority(job.job_id, Priority.CRITICAL)
        events = scheduler.list_events(job.job_id)
        assert any(e.event_type == "priority_changed" for e in events)

    def test_summary_counts_states(self, scheduler: JobScheduler) -> None:
        scheduler.create_job("ingest_files")
        scheduler.create_job("ingest_files")
        assert scheduler.summary()["pending"] == 2


class TestPriorityQueue:
    def test_critical_is_served_first(self, scheduler: JobScheduler) -> None:
        low = scheduler.create_job("thumbnail", priority=Priority.LOW)
        normal = scheduler.create_job("metadata", priority=Priority.NORMAL)
        critical = scheduler.create_job("recovery", priority=Priority.CRITICAL)
        high = scheduler.create_job("ingest", priority=Priority.HIGH)

        queue = scheduler.pending_queue()
        assert [j.job.job_id for j in queue] == [
            critical.job_id, high.job_id, normal.job_id, low.job_id
        ]

    def test_next_job_is_the_highest_priority(
        self, scheduler: JobScheduler
    ) -> None:
        scheduler.create_job("thumbnail", priority=Priority.LOW)
        critical = scheduler.create_job("recovery", priority=Priority.CRITICAL)
        assert scheduler.next_job().job_id == critical.job_id

    def test_same_priority_uses_age(self, scheduler: JobScheduler) -> None:
        first = scheduler.create_job("ingest", priority=Priority.HIGH)
        second = scheduler.create_job("ingest", priority=Priority.HIGH)
        assert scheduler.next_job().job_id == first.job_id

    def test_same_timestamp_uses_insertion_order(
        self, scheduler: JobScheduler
    ) -> None:
        """Two jobs created in the same millisecond keep their order.

        ``created_at`` only has millisecond resolution, so the row id is
        the tiebreak. Without it the order would be decided by a random
        job id and the queue would be unpredictable.
        """
        first = scheduler.create_job("ingest", priority=Priority.HIGH)
        second = scheduler.create_job("ingest", priority=Priority.HIGH)

        # Force the tie that used to make this flaky.
        scheduler.connection.execute(
            "UPDATE jobs SET created_at = '2026-01-01T00:00:00.000Z'"
        )
        scheduler.connection.commit()

        # The in-memory objects still hold the timestamps they were
        # inserted with; re-read them so the assertion is about the store.
        stored = {j.job_id: j for j in scheduler.list_jobs(state=JobState.PENDING)}
        assert (
            stored[first.job_id].created_at == stored[second.job_id].created_at
        )
        assert scheduler.next_job().job_id == first.job_id

    def test_running_jobs_leave_the_queue(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest")
        scheduler.transition(job.job_id, JobState.RUNNING)
        assert scheduler.pending_queue() == []

    def test_next_job_is_none_when_empty(self, scheduler: JobScheduler) -> None:
        assert scheduler.next_job() is None


class TestCheckpoint:
    def test_empty_checkpoint(self) -> None:
        assert Checkpoint().is_empty

    def test_advance_records_the_cursor(self) -> None:
        cp = Checkpoint().advance(cursor="file-1", processed=1, total=10)
        assert cp.cursor == "file-1"
        assert cp.processed == 1

    def test_advance_keeps_earlier_details(self) -> None:
        cp = Checkpoint().advance(cursor="file-1", processed=1, note="started")
        cp = cp.advance(cursor="file-2", processed=2)
        assert cp.details["note"] == "started"

    def test_round_trip_through_json(self) -> None:
        cp = Checkpoint().advance(cursor="file-2", processed=2, total=5, note="x")
        restored = Checkpoint.from_json(cp.to_json())
        assert restored.cursor == "file-2"
        assert restored.processed == 2
        assert restored.total == 5
        assert restored.details["note"] == "x"

    def test_empty_json_gives_an_empty_checkpoint(self) -> None:
        assert Checkpoint.from_json("").is_empty

    def test_broken_json_gives_an_empty_checkpoint(self) -> None:
        """An unreadable checkpoint must resume from the start, not skip."""
        restored = Checkpoint.from_json("not json at all")
        assert restored.processed == 0
        assert restored.cursor is None

    def test_progress_is_exposed(self) -> None:
        cp = Checkpoint().advance(processed=3, total=10)
        assert cp.progress.current == 3
        assert cp.progress.total == 10


class TestWorker:
    def test_job_runs_and_succeeds(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        ran = []

        def work(context: JobContext) -> str:
            ran.append(context.job.job_id)
            return "done"

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, work).result(timeout=10)

        assert ran == [job.job_id]
        assert scheduler.get(job.job_id).state is JobState.SUCCEEDED

    def test_failing_job_is_marked_failed(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")

        def work(context: JobContext) -> None:
            raise RuntimeError("disk on fire")

        with JobWorker(scheduler, thread_limit=2) as worker:
            future = worker.submit(job.job_id, work)
            with pytest.raises(RuntimeError):
                future.result(timeout=10)

        stored = scheduler.get(job.job_id)
        assert stored.state is JobState.FAILED
        assert "disk on fire" in stored.error_message

    def test_job_result_is_returned(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")

        with JobWorker(scheduler, thread_limit=2) as worker:
            future = worker.submit(job.job_id, lambda ctx: 42)
            assert future.result(timeout=10) == 42

    def test_thread_limit_is_used(self, scheduler: JobScheduler) -> None:
        worker = JobWorker(scheduler, thread_limit=3)
        assert worker.thread_limit == 3

    def test_default_limit_is_used(self, scheduler: JobScheduler) -> None:
        worker = JobWorker(scheduler)
        assert worker.thread_limit == worker_thread_limit()

    def test_run_next_picks_the_highest_priority(
        self, scheduler: JobScheduler
    ) -> None:
        scheduler.create_job("thumbnail", priority=Priority.LOW)
        critical = scheduler.create_job("recovery", priority=Priority.CRITICAL)
        seen = []

        with JobWorker(scheduler, thread_limit=2) as worker:
            future = worker.run_next(lambda ctx: seen.append(ctx.job.job_id))
            assert future is not None
            future.result(timeout=10)

        assert seen == [critical.job_id]

    def test_run_next_returns_none_when_idle(self, scheduler: JobScheduler) -> None:
        with JobWorker(scheduler, thread_limit=2) as worker:
            assert worker.run_next(lambda ctx: None) is None

    def test_checkpoint_is_persisted_during_the_job(
        self, scheduler: JobScheduler
    ) -> None:
        job = scheduler.create_job("ingest_files", total=3)

        def work(context: JobContext) -> None:
            for i in range(3):
                context.save_checkpoint(cursor=f"file-{i}", processed=i + 1, total=3)

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, work).result(timeout=10)

        stored = scheduler.get(job.job_id)
        checkpoint = Checkpoint.from_json(stored.checkpoint_data["raw"])
        assert checkpoint.cursor == "file-2"
        assert checkpoint.processed == 3

    def test_progress_is_visible_during_the_job(
        self, scheduler: JobScheduler
    ) -> None:
        job = scheduler.create_job("ingest_files", total=10)
        seen = []

        def work(context: JobContext) -> None:
            context.report_progress(5)
            seen.append(context.scheduler.get(context.job.job_id).progress.current)

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, work).result(timeout=10)

        assert seen == [5]
        assert scheduler.get(job.job_id).progress.current == 5

    def test_cancellation_stops_the_job(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files", total=5)
        processed = []

        def work(context: JobContext) -> None:
            for i in range(5):
                context.raise_if_cancelled()
                processed.append(i)
                context.save_checkpoint(cursor=str(i), processed=i + 1)
                if i == 1:
                    context.cancel()

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, work).result(timeout=10)

        assert processed == [0, 1]
        assert scheduler.get(job.job_id).state is JobState.CANCELLED

    def test_cancellation_leaves_a_checkpoint(
        self, scheduler: JobScheduler
    ) -> None:
        job = scheduler.create_job("ingest_files", total=5)

        def work(context: JobContext) -> None:
            for i in range(5):
                context.raise_if_cancelled()
                context.save_checkpoint(cursor=str(i), processed=i + 1)
                if i == 1:
                    context.cancel()

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, work).result(timeout=10)

        checkpoint = Checkpoint.from_json(
            scheduler.get(job.job_id).checkpoint_data["raw"]
        )
        assert checkpoint.processed == 2

    def test_context_loads_the_stored_checkpoint(
        self, scheduler: JobScheduler
    ) -> None:
        job = scheduler.create_job("ingest_files")
        scheduler.save_checkpoint(
            job.job_id, {"raw": Checkpoint().advance(cursor="file-9", processed=9).to_json()}
        )
        loaded = []

        def work(context: JobContext) -> None:
            loaded.append(context.load_checkpoint().cursor)

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, work).result(timeout=10)

        assert loaded == ["file-9"]

    def test_several_jobs_run_on_the_pool(self, scheduler: JobScheduler) -> None:
        jobs = [scheduler.create_job("ingest_files") for _ in range(4)]
        done = []
        lock = threading.Lock()

        def work(context: JobContext) -> None:
            with lock:
                done.append(context.job.job_id)

        with JobWorker(scheduler, thread_limit=3) as worker:
            futures = [worker.submit(j.job_id, work) for j in jobs]
            for future in futures:
                future.result(timeout=10)

        assert len(done) == 4
        for job in jobs:
            assert scheduler.get(job.job_id).state is JobState.SUCCEEDED

    def test_is_running_reports_the_state(self, scheduler: JobScheduler) -> None:
        job = scheduler.create_job("ingest_files")
        release = threading.Event()
        entered = threading.Event()

        def work(context: JobContext) -> None:
            entered.set()
            release.wait(timeout=5)

        with JobWorker(scheduler, thread_limit=2) as worker:
            worker.submit(job.job_id, work)
            assert entered.wait(timeout=5)
            assert worker.is_running(job.job_id)
            release.set()
            time.sleep(0.05)
