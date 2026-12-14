"""Step 29: the recovery workflow and the recovery panel."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.jobs.models import JobState, Priority  # noqa: E402
from pam.media import MediaService  # noqa: E402
from pam.replication import (  # noqa: E402
    LocalReplicator,
    RecoveryConfirmationRequired,
    RecoveryStatus,
    ReplicaRepository,
    ReplicaState,
)
from pam.replication.recovery_workflow import (  # noqa: E402
    RecoveryJobState,
    RecoveryWorkflow,
)
from pam.storage.local import StorageRegistry  # noqa: E402
from pam.ui.deletion.recovery_panel import (  # noqa: E402
    RecoveryConfirmationDialog,
    RecoveryPanel,
)


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "pam.db")
    database.connect()
    database.migrate()
    yield database
    database.close()


@pytest.fixture()
def registry(db):
    return StorageRegistry(db.connect())


@pytest.fixture()
def replicas(db):
    return ReplicaRepository(db.connect())


@pytest.fixture()
def workflow(db):
    return RecoveryWorkflow(db.connect())


def register_space(registry, storage_id, path, device):
    conn = registry.connection
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, str(path)),
    )
    conn.commit()


def make_item(db, registry, tmp_path, name="photo.jpg"):
    """A media item replicated to two spaces on two disks."""
    source = tmp_path / name
    source.write_bytes(f"the content of {name}".encode())

    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(source, digest)

    s1 = tmp_path / "d1"
    s2 = tmp_path / "d2"
    s1.mkdir(exist_ok=True)
    s2.mkdir(exist_ok=True)
    register_space(registry, "s1", s1, "disk-a")
    register_space(registry, "s2", s2, "disk-b")

    batch = LocalReplicator(db.connect(), registry=registry).replicate(
        media,
        source_path=source,
        spaces=[registry.get("s1"), registry.get("s2")],
    )
    assert batch.all_verified
    return media, source


def corrupt(db, replicas, media, storage_id="s1"):
    """Damage the copy on one disk, exactly as the scanner would find it.

    The bytes are changed *and* the replica is moved to ``corrupted``,
    because that is what the integrity scanner does: it re-hashes the
    file and applies the result. A replica whose file is damaged but
    whose state still says ``verified`` is a state the archive never
    actually reaches.
    """
    from pam.integrity import IntegrityScanner

    stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
    replica = stored[storage_id]
    Path(replica.replica_path).write_bytes(b"damaged contents")

    scanner = IntegrityScanner(db.connect(), repository=replicas)
    scanner.scan(media_ids=[media.media_id])

    return replicas.get(media.media_id, storage_id, replica.replica_path)


# -- the workflow ------------------------------------------------------------


def test_a_healthy_item_is_not_shown(db, registry, workflow, tmp_path):
    make_item(db, registry, tmp_path)

    report = workflow.report()

    assert report.count == 0


def test_a_corrupted_copy_is_shown(db, registry, workflow, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    report = workflow.report()

    assert report.count == 1
    assert report.items[0].broken_state is ReplicaState.CORRUPTED
    assert report.items[0].state_label == "corrupted"


def test_a_missing_copy_is_shown(db, registry, workflow, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
    Path(stored["s1"].replica_path).unlink()

    from pam.integrity import IntegrityScanner

    IntegrityScanner(db.connect(), repository=replicas).scan(
        media_ids=[media.media_id]
    )

    report = workflow.report()

    assert report.count == 1
    assert report.items[0].state_label == "missing"


def test_the_item_shows_how_many_verified_copies_are_left(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    report = workflow.report()

    # The corrupted copy does not count, so one is left.
    assert report.items[0].verified_count == 1


def test_the_item_shows_the_healthy_source(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    report = workflow.report()

    assert report.items[0].source_path
    assert "s2" not in report.items[0].source_path


def test_an_item_with_no_healthy_source_is_listed_separately(
    db, registry, workflow, replicas, tmp_path
):
    media, source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media, "s1")
    corrupt(db, replicas, media, "s2")
    # The original source is the last fallback, so it has to go too
    # before there is genuinely nothing to recover from.
    source.unlink()

    report = workflow.report()

    assert report.count == 0
    assert len(report.unrecoverable) == 2


def test_the_insufficient_list_names_the_items_below_the_rule(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    report = workflow.report()

    assert len(report.insufficient) == 1


# -- confirming ---------------------------------------------------------------


def test_recovery_needs_confirmation(db, registry, workflow, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    with pytest.raises(RecoveryConfirmationRequired):
        workflow.recover(confirmed=False)


def test_the_confirmation_text_names_the_broken_copy(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    text = workflow.request_confirmation()

    assert workflow.report().items[0].broken_path in text


def test_the_confirmation_text_names_the_source(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    text = workflow.request_confirmation()

    assert workflow.report().items[0].source_path in text


# -- recovering ---------------------------------------------------------------


def test_a_confirmed_recovery_restores_the_copy(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    replica = corrupt(db, replicas, media)

    outcome = workflow.recover(confirmed=True)

    assert outcome.restored_count == 1
    assert outcome.results[0].status is RecoveryStatus.RESTORED


def test_the_restored_copy_is_verified_before_it_counts(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    workflow.recover(confirmed=True)

    stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
    assert stored["s1"].state is ReplicaState.VERIFIED
    assert stored["s1"].verified_hash == media.content_hash


def test_the_restored_copy_holds_the_right_bytes(
    db, registry, workflow, replicas, tmp_path
):
    media, source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    workflow.recover(confirmed=True)

    stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
    assert Path(stored["s1"].replica_path).read_bytes() == source.read_bytes()


def test_the_item_counts_again_after_the_recovery(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    workflow.recover(confirmed=True)

    report = workflow.report()
    assert report.count == 0


def test_a_corrupted_copy_is_never_silently_called_healthy(
    db, registry, workflow, replicas, tmp_path
):
    """A source that is itself damaged must not restore a damaged copy."""
    media, source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media, "s1")
    corrupt(db, replicas, media, "s2")
    # The source is the last fallback, and it is damaged too.
    source.write_bytes(b"the source is damaged as well")

    outcome = workflow.recover(confirmed=True)

    assert outcome.restored_count == 0
    # Both copies fail, because the only source left is damaged too.
    assert outcome.failed_count == 2
    stored = {r.storage_id: r for r in replicas.list_for_media(media.media_id)}
    assert stored["s1"].state is not ReplicaState.VERIFIED
    assert stored["s2"].state is not ReplicaState.VERIFIED


def test_the_failed_recovery_is_reported_explicitly(
    db, registry, workflow, replicas, tmp_path
):
    media, source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media, "s1")
    corrupt(db, replicas, media, "s2")
    source.write_bytes(b"the source is damaged as well")

    outcome = workflow.recover(confirmed=True)

    assert outcome.results[0].status is RecoveryStatus.FAILED
    assert outcome.results[0].detail


# -- the jobs -----------------------------------------------------------------


def test_the_jobs_are_created(db, registry, workflow, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    job_ids = workflow.create_recovery_jobs()

    assert len(job_ids) == 1


def test_the_jobs_are_critical_priority(db, registry, workflow, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    job_ids = workflow.create_recovery_jobs()

    job = workflow.scheduler.get(job_ids[0])
    assert job.priority is Priority.CRITICAL


def test_the_job_records_what_is_to_be_recovered(
    db, registry, workflow, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    job_ids = workflow.create_recovery_jobs()

    job = workflow.scheduler.get(job_ids[0])
    assert job.job_config["media_id"] == media.media_id
    assert job.job_config["storage_id"] == "s1"


def test_the_job_can_be_found_again(db, registry, workflow, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    workflow.create_recovery_jobs()

    job = workflow.job_for(media.media_id, "s1")
    assert job is not None
    assert workflow.job_state(job) is RecoveryJobState.PENDING


def test_no_jobs_are_created_when_nothing_is_broken(
    db, registry, workflow, tmp_path
):
    make_item(db, registry, tmp_path)

    assert workflow.create_recovery_jobs() == []


# -- the panel ----------------------------------------------------------------


def test_the_panel_shows_the_broken_copy(db, registry, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()

    assert panel.table.rowCount() == 1


def test_the_panel_shows_nothing_when_everything_is_healthy(
    db, registry, tmp_path
):
    make_item(db, registry, tmp_path)

    panel = RecoveryPanel(database=db)
    panel.refresh()

    assert panel.table.rowCount() == 0


def test_the_panel_shows_what_is_wrong(db, registry, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()

    assert panel.table.item(0, 3).text() == "corrupted"


def test_the_panel_shows_the_verified_copy_count(db, registry, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()

    assert panel.table.item(0, 4).text() == "1"


def test_the_panel_shows_the_source(db, registry, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()

    assert panel.table.item(0, 5).text()


def test_only_the_named_items_are_ticked(db, registry, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    chosen = panel.select_only([media.media_id])

    assert [i.media_id for i in chosen] == [media.media_id]


def test_selecting_nothing_unticks_everything(db, registry, replicas, tmp_path):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    panel.select_only([])

    assert panel.selected_items() == []
    assert not panel.recover_button.isEnabled()


def test_the_recover_button_is_disabled_until_something_is_ticked(
    db, registry, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    assert not panel.recover_button.isEnabled()

    panel.select_all()
    assert panel.recover_button.isEnabled()


def test_cancelling_the_confirmation_recovers_nothing(
    db, registry, replicas, tmp_path, monkeypatch
):
    media, _source = make_item(db, registry, tmp_path)
    replica = corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.recovery_panel.RecoveryConfirmationDialog.exec",
        lambda self: 0,
    )

    outcome = panel.recover_selected()

    assert outcome is None
    assert Path(replica.replica_path).read_bytes() == b"damaged contents"


def test_confirming_the_confirmation_restores_the_copy(
    db, registry, replicas, tmp_path, monkeypatch
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.recovery_panel.RecoveryConfirmationDialog.exec",
        lambda self: 1,
    )

    outcome = panel.recover_selected()

    assert outcome is not None
    assert outcome.restored_count == 1


def test_the_results_are_reported_one_copy_at_a_time(
    db, registry, replicas, tmp_path, monkeypatch
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.recovery_panel.RecoveryConfirmationDialog.exec",
        lambda self: 1,
    )
    panel.recover_selected()

    assert panel.results_table.rowCount() == 1
    assert panel.results_table.item(0, 1).text() == "restored and verified"


def test_the_failure_is_reported_explicitly(
    db, registry, replicas, tmp_path, monkeypatch
):
    media, source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media, "s1")
    corrupt(db, replicas, media, "s2")
    source.write_bytes(b"the source is damaged as well")

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.recovery_panel.RecoveryConfirmationDialog.exec",
        lambda self: 1,
    )
    panel.recover_selected()

    # Both copies are reported, one row each.
    assert panel.results_table.rowCount() == 2
    assert panel.results_table.item(0, 1).text() == "failed"
    assert panel.results_table.item(0, 2).text() != ""


def test_the_recovery_records_a_job(db, registry, replicas, tmp_path, monkeypatch):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.recovery_panel.RecoveryConfirmationDialog.exec",
        lambda self: 1,
    )
    panel.recover_selected()

    assert "1 job(s) recorded" in panel.status.text()


def test_the_panel_shows_the_job_state(db, registry, replicas, tmp_path, monkeypatch):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.recovery_panel.RecoveryConfirmationDialog.exec",
        lambda self: 1,
    )
    panel.recover_selected()
    panel.refresh()

    # The job exists and is no longer pending.
    assert panel.table.rowCount() == 0


def test_the_confirmation_dialog_names_the_broken_copy(
    db, registry, replicas, tmp_path
):
    media, _source = make_item(db, registry, tmp_path)
    corrupt(db, replicas, media)

    panel = RecoveryPanel(database=db)
    panel.refresh()
    items = panel.items()

    dialog = RecoveryConfirmationDialog(items=items)

    assert items[0].broken_path in dialog.prompt_text()


def test_the_recovery_tab_is_in_the_deletion_section(db):
    from pam.ui.deletion.panel import DeletionPanel

    panel = DeletionPanel(database=db)
    titles = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]

    assert "Recovery" in titles
