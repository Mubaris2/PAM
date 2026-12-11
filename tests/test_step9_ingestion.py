"""Step 9: the directory and removable media ingestion workflow."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.ingestion import (
    DiscoveryOptions,
    InclusionState,
    IngestionSource,
    IngestionWorkflow,
    MediaDiscovery,
    SourceType,
)
from pam.jobs import JobScheduler, JobState
from pam.storage.discovery import DeviceInfo, StaticDeviceResolver


@pytest.fixture
def workflow(db) -> IngestionWorkflow:
    return IngestionWorkflow(db.connect())


def make_files(root: Path, names: list[str]) -> None:
    """Create small files with distinct content."""
    for index, name in enumerate(names):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"content for {name} {index}".encode())


def digest_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestDiscovery:
    def test_finds_images_and_videos(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "b.mp4", "c.png"])
        source = IngestionSource("s1", str(tmp_path))
        found = MediaDiscovery().discover(source)
        names = {f.filename for f in found}
        assert names == {"a.jpg", "b.mp4", "c.png"}

    def test_ignores_unsupported_files(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "notes.txt", "archive.zip"])
        source = IngestionSource("s1", str(tmp_path))
        found = MediaDiscovery().discover(source)
        assert {f.filename for f in found} == {"a.jpg"}

    def test_unsupported_files_can_be_included(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "notes.txt"])
        source = IngestionSource("s1", str(tmp_path))
        discovery = MediaDiscovery(options=DiscoveryOptions(include_unsupported=True))
        found = discovery.discover(source)
        assert len(found) == 2

    def test_recurses_into_subdirectories(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["top.jpg", "sub/deep.jpg"])
        source = IngestionSource("s1", str(tmp_path))
        found = MediaDiscovery().discover(source)
        assert len(found) == 2

    def test_skips_hidden_directories(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", ".hidden/b.jpg"])
        source = IngestionSource("s1", str(tmp_path))
        found = MediaDiscovery().discover(source)
        assert {f.filename for f in found} == {"a.jpg"}

    def test_skips_system_directories(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "lost+found/b.jpg"])
        source = IngestionSource("s1", str(tmp_path))
        found = MediaDiscovery().discover(source)
        assert {f.filename for f in found} == {"a.jpg"}

    def test_skips_hidden_files(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", ".hidden.jpg"])
        source = IngestionSource("s1", str(tmp_path))
        found = MediaDiscovery().discover(source)
        assert {f.filename for f in found} == {"a.jpg"}

    def test_symlinks_are_not_followed_by_default(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside"
        outside.mkdir()
        make_files(outside, ["secret.jpg"])
        source_dir = tmp_path / "source"
        source_dir.mkdir()
        (source_dir / "link.jpg").symlink_to(outside / "secret.jpg")
        source = IngestionSource("s1", str(source_dir))
        found = MediaDiscovery().discover(source)
        assert found == []

    def test_max_depth_limits_the_walk(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "one/b.jpg", "one/two/c.jpg"])
        source = IngestionSource("s1", str(tmp_path))
        discovery = MediaDiscovery(options=DiscoveryOptions(max_depth=1))
        found = discovery.discover(source)
        names = {f.filename for f in found}
        assert "a.jpg" in names
        assert "c.jpg" not in names

    def test_min_size_filters_small_files(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["small.jpg", "big.jpg"])
        (tmp_path / "big.jpg").write_bytes(b"x" * 10000)
        source = IngestionSource("s1", str(tmp_path))
        discovery = MediaDiscovery(options=DiscoveryOptions(min_size_bytes=1000))
        found = discovery.discover(source)
        assert {f.filename for f in found} == {"big.jpg"}

    def test_a_single_file_source_is_discovered(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["one.jpg"])
        source = IngestionSource("s1", str(tmp_path / "one.jpg"))
        found = MediaDiscovery().discover(source)
        assert len(found) == 1

    def test_missing_source_finds_nothing(self, tmp_path: Path) -> None:
        source = IngestionSource("s1", str(tmp_path / "nope"))
        assert MediaDiscovery().discover(source) == []

    def test_discovery_does_not_change_anything(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg"])
        before = sorted(p.name for p in tmp_path.iterdir())
        source = IngestionSource("s1", str(tmp_path))
        MediaDiscovery().discover(source)
        assert sorted(p.name for p in tmp_path.iterdir()) == before


class TestSourceDescription:
    def test_a_plain_directory_is_a_directory_source(self, tmp_path: Path) -> None:
        source = MediaDiscovery().describe_source(tmp_path)
        assert source.source_type is SourceType.DIRECTORY
        assert not source.is_removable

    def test_a_removable_device_is_recognised(self, tmp_path: Path) -> None:
        resolver = StaticDeviceResolver({
            str(tmp_path): DeviceInfo(
                device_path="/dev/sdb1",
                physical_device_id="serial:USB123",
                filesystem_uuid="uuid-of-the-usb-stick",
                is_removable=True,
            )
        })
        source = MediaDiscovery(device_resolver=resolver).describe_source(tmp_path)
        assert source.source_type is SourceType.REMOVABLE
        assert source.is_removable
        assert source.storage_id == "uuid-of-the-usb-stick"

    def test_a_removable_device_is_identified_by_its_uuid(
        self, tmp_path: Path
    ) -> None:
        """The UUID survives a remount, the mount point does not."""
        resolver = StaticDeviceResolver({
            str(tmp_path): DeviceInfo(
                device_path="/dev/sdb1",
                physical_device_id="serial:USB123",
                filesystem_uuid="stable-uuid",
                is_removable=True,
            )
        })
        source = MediaDiscovery(device_resolver=resolver).describe_source(tmp_path)
        assert source.storage_id == "stable-uuid"
        assert source.physical_device_id == "serial:USB123"

    def test_a_single_file_is_a_file_source(self, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = MediaDiscovery().describe_source(tmp_path / "a.jpg")
        assert source.source_type is SourceType.FILE


class TestWorkflowDiscovery:
    def test_discovered_items_are_recorded_as_pending(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.mp4"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        assert len(items) == 2
        for item in items:
            assert item.inclusion_state is InclusionState.PENDING

    def test_items_are_persisted(self, workflow: IngestionWorkflow, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        workflow.discover(source, extract=False)
        assert len(workflow.list_items(source.source_id)) == 1

    def test_unsupported_files_are_not_candidates(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "notes.txt"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        assert [i.filename for i in items] == ["a.jpg"]

    def test_rediscovery_keeps_the_users_decisions(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        """Re-running discovery must not wipe earlier decisions."""
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.skip(items[0])

        workflow.discover(source, extract=False)
        states = {i.filename: i.inclusion_state for i in workflow.list_items(source.source_id)}
        assert states["a.jpg"] is InclusionState.SKIP

    def test_metadata_is_extracted_during_discovery(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        """Metadata is pulled during discovery so the user can review it."""
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=True)
        # No extractor is installed for a fake JPEG, so the metadata may be
        # empty, but the extraction must have been attempted and must not
        # have raised.
        assert isinstance(items[0].metadata, dict)

    def test_extraction_failure_does_not_stop_discovery(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=True)
        assert len(items) == 2


class TestInclusionStates:
    def test_an_item_starts_pending(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        assert item.inclusion_state is InclusionState.PENDING

    def test_accept_one_item(self, workflow: IngestionWorkflow, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.accept(item)
        assert workflow.find_item(source.source_id, item.file_path).inclusion_state \
            is InclusionState.ACCEPT

    def test_skip_one_item(self, workflow: IngestionWorkflow, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.skip(item)
        assert workflow.find_item(source.source_id, item.file_path).inclusion_state \
            is InclusionState.SKIP

    def test_bulk_accept(self, workflow: IngestionWorkflow, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg", "c.jpg"])
        source = workflow.add_source(tmp_path)
        workflow.discover(source, extract=False)
        assert workflow.accept_all(source.source_id) == 3
        assert all(
            i.inclusion_state is InclusionState.ACCEPT
            for i in workflow.list_items(source.source_id)
        )

    def test_bulk_skip(self, workflow: IngestionWorkflow, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        workflow.discover(source, extract=False)
        assert workflow.skip_all(source.source_id) == 2
        assert all(
            i.inclusion_state is InclusionState.SKIP
            for i in workflow.list_items(source.source_id)
        )

    def test_bulk_accept_of_a_subset(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg", "c.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        chosen = [i.file_path for i in items if i.filename != "b.jpg"]
        workflow.accept_all(source.source_id, only=chosen)
        states = {i.filename: i.inclusion_state for i in workflow.list_items(source.source_id)}
        assert states["b.jpg"] is InclusionState.PENDING
        assert states["a.jpg"] is InclusionState.ACCEPT

    def test_items_can_be_filtered_by_state(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.skip(items[0])
        skipped = workflow.list_items(source.source_id, state=InclusionState.SKIP)
        assert len(skipped) == 1

    def test_skipped_items_can_be_found_again(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        """The spec requires excluded items to be findable and revisable."""
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.skip(items[0])
        found = workflow.find_skipped(source.source_id)
        assert len(found) == 1

    def test_an_item_can_be_reincluded(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.skip(item)
        workflow.reinclude(item)
        assert workflow.find_item(source.source_id, item.file_path).inclusion_state \
            is InclusionState.PENDING

    def test_reset_pending(self, workflow: IngestionWorkflow, tmp_path: Path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        workflow.discover(source, extract=False)
        workflow.accept_all(source.source_id)
        workflow.reset_pending(source.source_id)
        assert all(
            i.inclusion_state is InclusionState.PENDING
            for i in workflow.list_items(source.source_id)
        )

    def test_skipping_does_not_touch_the_file(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        """A skipped file stays exactly where it was."""
        make_files(tmp_path, ["a.jpg"])
        target = tmp_path / "a.jpg"
        before = target.read_bytes()
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.skip(item)
        assert target.exists()
        assert target.read_bytes() == before


class TestDeletionSafety:
    def test_a_skipped_item_is_not_a_deletion_candidate(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.skip(item)
        assert not item.is_deletion_candidate

    def test_a_pending_item_is_not_a_deletion_candidate(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        assert not item.is_deletion_candidate

    def test_a_skipped_item_never_becomes_one_after_a_bulk_accept(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.skip(items[0])
        workflow.accept_all(source.source_id, only=[items[1].file_path])
        skipped = workflow.find_item(source.source_id, items[0].file_path)
        assert skipped.inclusion_state is InclusionState.SKIP
        assert not skipped.is_deletion_candidate


class TestCommit:
    def test_jobs_are_created_for_accepted_items(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.accept(items[0])

        job_ids = workflow.commit(source.source_id)
        assert len(job_ids) == 1

    def test_no_jobs_for_skipped_items(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.skip(item)
        assert workflow.commit(source.source_id) == []

    def test_no_jobs_for_pending_items(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        workflow.discover(source, extract=False)
        assert workflow.commit(source.source_id) == []

    def test_a_parent_job_is_created(
        self, workflow: IngestionWorkflow, db, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.accept(items[0])
        workflow.commit(source.source_id)

        scheduler = JobScheduler(db.connect())
        parents = scheduler.list_jobs(job_type="ingest_item_batch")
        assert len(parents) == 1
        assert len(scheduler.list_children(parents[0].job_id)) == 1

    def test_children_carry_the_file_path(
        self, workflow: IngestionWorkflow, db, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.accept(items[0])
        workflow.commit(source.source_id)

        scheduler = JobScheduler(db.connect())
        child = scheduler.list_children(scheduler.list_jobs(job_type="ingest_item_batch")[0].job_id)[0]
        assert child.job_config["file_path"] == items[0].file_path

    def test_ingestion_jobs_are_high_priority(
        self, workflow: IngestionWorkflow, db, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        workflow.accept(items[0])
        workflow.commit(source.source_id)

        scheduler = JobScheduler(db.connect())
        child = scheduler.list_children(scheduler.list_jobs(job_type="ingest_item_batch")[0].job_id)[0]
        assert child.priority.value == "high"


class TestIngestItem:
    def test_accepted_content_is_registered(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.accept(item)

        media_id, created = workflow.ingest_item(item)
        assert created
        assert media_id
        assert workflow.find_item(source.source_id, item.file_path).media_id == media_id

    def test_the_original_source_path_is_recorded(
        self, workflow: IngestionWorkflow, db, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.accept(item)
        media_id, _ = workflow.ingest_item(item)

        row = db.connect().execute(
            "SELECT original_source_path FROM logical_media WHERE media_id = ?",
            (media_id,),
        ).fetchone()
        assert row["original_source_path"] == str(tmp_path / "a.jpg")

    def test_duplicate_content_is_one_logical_item(
        self, workflow: IngestionWorkflow, tmp_path: Path
    ) -> None:
        first = tmp_path / "one"
        second = tmp_path / "two"
        first.mkdir()
        second.mkdir()
        make_files(first, ["a.jpg"])
        make_files(second, ["a.jpg"])

        source = workflow.add_source(tmp_path)
        items = workflow.discover(source, extract=False)
        for item in items:
            workflow.accept(item)

        ids = [workflow.ingest_item(item)[0] for item in items]
        assert ids[0] == ids[1]

    def test_a_skipped_item_leaves_no_trace_in_the_archive(
        self, workflow: IngestionWorkflow, db, tmp_path: Path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        source = workflow.add_source(tmp_path)
        item = workflow.discover(source, extract=False)[0]
        workflow.skip(item)

        row = db.connect().execute(
            "SELECT COUNT(*) AS n FROM logical_media"
        ).fetchone()
        assert row["n"] == 0
