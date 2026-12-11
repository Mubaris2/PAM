"""Step 12: missing replica detection and reconnection reconciliation."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.deletion import (
    DeletionStatus,
    EligibilityCalculator,
    ReconnectWorkflow,
)
from pam.replication import (
    DisconnectOutcome,
    LocalReplicator,
    ReconnectOutcome,
    ReplicaRepository,
    ReplicaState,
    StorageReconciler,
)
from pam.storage.local import StorageRegistry


@pytest.fixture
def registry(db) -> StorageRegistry:
    return StorageRegistry(db.connect())


@pytest.fixture
def replicas(db) -> ReplicaRepository:
    return ReplicaRepository(db.connect())


@pytest.fixture
def reconciler(db, registry, replicas) -> StorageReconciler:
    return StorageReconciler(
        db.connect(), registry=registry, repository=replicas
    )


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


def make_item(db, registry, tmp_path: Path, name: str = "photo.jpg", tag: str = "s"):
    """A media item replicated to two spaces on two disks."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = tmp_path / name
    source.write_bytes(f"content for {name}".encode())
    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    from pam.media import MediaService

    media, _ = MediaService(registry.connection).register_file(source, digest)

    s1 = tmp_path / "d1"
    s2 = tmp_path / "d2"
    s1.mkdir(exist_ok=True)
    s2.mkdir(exist_ok=True)
    id1 = f"{tag}1"
    id2 = f"{tag}2"
    register_space(registry, id1, s1, f"{tag}-disk-a")
    register_space(registry, id2, s2, f"{tag}-disk-b")

    batch = LocalReplicator(registry.connection, registry=registry).replicate(
        media,
        source_path=source,
        spaces=[registry.get(id1), registry.get(id2)],
    )
    assert batch.all_verified
    return media, source, batch


class TestDisconnect:
    def test_disconnecting_marks_the_space_unavailable(
        self, reconciler: StorageReconciler, registry, tmp_path: Path
    ) -> None:
        make_item(None, registry, tmp_path)

        report = reconciler.disconnect("s1")
        assert report.outcome is DisconnectOutcome.UNAVAILABLE
        assert not registry.get("s1").is_available

    def test_disconnecting_marks_its_replicas_missing(
        self, reconciler: StorageReconciler, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)

        report = reconciler.disconnect("s1")
        assert report.replicas_marked_missing == 1

        stored = replicas.list_for_media(media.media_id)
        by_space = {r.storage_id: r for r in stored}
        assert by_space["s1"].state is ReplicaState.MISSING

    def test_a_missing_replica_stops_counting(
        self, reconciler: StorageReconciler, registry, calculator, tmp_path: Path
    ) -> None:
        """The dangerous direction: a copy you cannot see must not count."""
        media, _source, _batch = make_item(None, registry, tmp_path)
        assert calculator.evaluate(media.media_id).is_eligible

        reconciler.disconnect("s1")

        result = calculator.evaluate(media.media_id)
        assert not result.is_eligible
        assert result.independent_verified_count == 1

    def test_the_other_space_is_untouched(
        self, reconciler: StorageReconciler, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)

        reconciler.disconnect("s1")

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert stored["s2"].state is ReplicaState.VERIFIED

    def test_disconnecting_twice_is_not_an_error(
        self, reconciler: StorageReconciler, registry, tmp_path: Path
    ) -> None:
        make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        report = reconciler.disconnect("s1")
        assert report.outcome is DisconnectOutcome.ALREADY_UNAVAILABLE
        assert report.replicas_marked_missing == 0

    def test_an_unknown_space_is_reported(
        self, reconciler: StorageReconciler
    ) -> None:
        report = reconciler.disconnect("does-not-exist")
        assert report.outcome is DisconnectOutcome.UNAVAILABLE
        assert "registered" in report.detail
        assert report.replicas_marked_missing == 0

    def test_missing_replicas_are_listed(
        self, reconciler: StorageReconciler, registry, tmp_path: Path
    ) -> None:
        make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        missing = reconciler.missing_replicas()
        assert len(missing) == 1
        assert missing[0].storage_id == "s1"


class TestReconnect:
    def test_reconnecting_marks_the_space_available(
        self, reconciler: StorageReconciler, registry, tmp_path: Path
    ) -> None:
        make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        report = reconciler.reconnect("s1")
        assert report.outcome is ReconnectOutcome.RECONNECTED
        assert registry.get("s1").is_available

    def test_reconnecting_verifies_the_missing_replica(
        self, reconciler: StorageReconciler, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        report = reconciler.reconnect("s1")
        assert report.checked == 1
        assert report.verified == 1
        assert report.all_verified

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert stored["s1"].state is ReplicaState.VERIFIED

    def test_the_copy_becomes_eligible_again(
        self, reconciler: StorageReconciler, registry, calculator, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")
        assert not calculator.evaluate(media.media_id).is_eligible

        reconciler.reconnect("s1")
        assert calculator.evaluate(media.media_id).is_eligible

    def test_a_damaged_copy_comes_back_corrupted_not_verified(
        self, reconciler: StorageReconciler, registry, replicas, tmp_path: Path
    ) -> None:
        """The disk came back, but the file on it is damaged."""
        media, _source, _batch = make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        # Damage the copy while the disk is "away".
        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        Path(stored["s1"].replica_path).write_bytes(b"damaged")

        report = reconciler.reconnect("s1")
        assert report.verified == 0
        assert report.corrupted == 1

        after = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert after["s1"].state is ReplicaState.CORRUPTED

    def test_a_deleted_copy_comes_back_missing(
        self, reconciler: StorageReconciler, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        Path(stored["s1"].replica_path).unlink()

        report = reconciler.reconnect("s1")
        assert report.verified == 0
        assert report.still_missing == 1

    def test_a_damaged_copy_does_not_make_the_source_eligible(
        self, reconciler: StorageReconciler, registry, calculator, replicas,
        tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        Path(stored["s1"].replica_path).write_bytes(b"damaged")

        reconciler.reconnect("s1")
        assert not calculator.evaluate(media.media_id).is_eligible

    def test_the_mount_path_can_be_updated_on_reconnect(
        self, reconciler: StorageReconciler, registry, tmp_path: Path
    ) -> None:
        make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        new_mount = tmp_path / "d1"
        reconciler.reconnect("s1", mount_path=str(new_mount))
        assert registry.get("s1").mount_path == str(new_mount)

    def test_reconnecting_twice_is_not_an_error(
        self, reconciler: StorageReconciler, registry, tmp_path: Path
    ) -> None:
        make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")
        reconciler.reconnect("s1")

        report = reconciler.reconnect("s1")
        assert report.outcome is ReconnectOutcome.ALREADY_AVAILABLE

    def test_the_storage_can_be_scanned_without_changing_state(
        self, reconciler: StorageReconciler, registry, replicas, tmp_path: Path
    ) -> None:
        media, _source, _batch = make_item(None, registry, tmp_path)
        reconciler.disconnect("s1")

        found = reconciler.scan_storage("s1")
        assert len(found) == 1

        # The scan is read-only: the replica is still marked missing.
        stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
        assert stored["s1"].state is ReplicaState.MISSING


class TestReconnectDeletion:
    def test_one_confirmation_covers_the_whole_batch(
        self, db, registry, reconciler, tmp_path: Path
    ) -> None:
        """The spec asks for one Yes/No, not one per file."""
        from pam.deletion import ReconnectWorkflow

        # Three items, each with two copies on two disks.
        for index in range(3):
            make_item(
                db, registry, tmp_path / f"item{index}", f"photo{index}.jpg",
                tag=f"b{index}",
            )

        workflow = ReconnectWorkflow(db.connect())
        before = set()

        # Disconnect the "a" space of every item: nothing is eligible now.
        for index in range(3):
            reconciler.disconnect(f"b{index}1")
        assert workflow.deletion.candidates() == []

        # Reconnect every "a" space: everything becomes eligible at once.
        for index in range(3):
            reconciler.reconnect(f"b{index}1")

        decision = workflow.prepare(
            [f"b{i}1" for i in range(3)], before=before
        )
        assert decision.count == 3
        # One prompt, naming every file.
        assert decision.prompt.count("  - ") == 3
        assert "Delete all of these source files now?" in decision.prompt

    def test_declining_deletes_nothing(
        self, db, registry, reconciler, tmp_path: Path
    ) -> None:
        from pam.deletion import ReconnectWorkflow

        media, source, _batch = make_item(db, registry, tmp_path)
        reconciler.disconnect("s1")
        reconciler.reconnect("s1")

        workflow = ReconnectWorkflow(db.connect())
        decision = workflow.prepare(["s1"], before=set())

        outcome = workflow.confirm(decision, confirmed=False)
        assert outcome is None
        assert source.exists()

    def test_confirming_deletes_the_batch(
        self, db, registry, reconciler, tmp_path: Path
    ) -> None:
        from pam.deletion import ReconnectWorkflow

        media, source, _batch = make_item(db, registry, tmp_path)
        reconciler.disconnect("s1")
        reconciler.reconnect("s1")

        workflow = ReconnectWorkflow(db.connect())
        decision = workflow.prepare(["s1"], before=set())

        outcome = workflow.confirm(decision, confirmed=True)
        assert outcome is not None
        assert outcome.deleted_count == 1
        assert not source.exists()

    def test_the_copies_survive_the_batch_deletion(
        self, db, registry, reconciler, replicas, tmp_path: Path
    ) -> None:
        from pam.deletion import ReconnectWorkflow

        media, source, _batch = make_item(db, registry, tmp_path)
        reconciler.disconnect("s1")
        reconciler.reconnect("s1")

        workflow = ReconnectWorkflow(db.connect())
        workflow.confirm(workflow.prepare(["s1"], before=set()), confirmed=True)

        assert replicas.count_verified(media.media_id) == 2
        for replica in replicas.list_for_media(media.media_id):
            assert Path(replica.replica_path).exists()

    def test_only_newly_eligible_items_are_offered(
        self, db, registry, reconciler, tmp_path: Path
    ) -> None:
        """A source that was already a candidate is not re-offered."""
        from pam.deletion import ReconnectWorkflow

        make_item(db, registry, tmp_path, "one.jpg")
        workflow = ReconnectWorkflow(db.connect())

        # Everything is already eligible before any disconnect.
        before = {c.media_id for c in workflow.deletion.candidates()}
        assert before

        reconciler.disconnect("s1")
        reconciler.reconnect("s1")

        decision = workflow.prepare(["s1"], before=before)
        assert decision.is_empty
        assert "No source files became newly eligible" in decision.prompt

    def test_an_empty_decision_deletes_nothing(
        self, db, registry, tmp_path: Path
    ) -> None:
        from pam.deletion import ReconnectWorkflow

        workflow = ReconnectWorkflow(db.connect())
        decision = workflow.prepare(["s1"], before=set())
        assert decision.is_empty
        assert workflow.confirm(decision, confirmed=True) is None

    def test_the_decision_names_the_storage_spaces(
        self, db, registry, reconciler, tmp_path: Path
    ) -> None:
        from pam.deletion import ReconnectWorkflow

        make_item(db, registry, tmp_path)
        reconciler.disconnect("s1")
        reconciler.reconnect("s1")

        workflow = ReconnectWorkflow(db.connect())
        decision = workflow.prepare(["s1"], before=set())
        assert decision.storage_ids == ["s1"]
        assert "1 storage space(s)" in decision.prompt
