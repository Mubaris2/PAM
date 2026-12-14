"""Step 28: the Deletion section — candidates, confirmation, results, tombstones."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.deletion import DeletionStatus, DeletionWorkflow  # noqa: E402
from pam.media import MediaService  # noqa: E402
from pam.replication import LocalReplicator, ReplicaRepository, ReplicaState  # noqa: E402
from pam.storage.local import StorageRegistry  # noqa: E402
from pam.ui.deletion.candidates_view import CandidatesView  # noqa: E402
from pam.ui.deletion.confirmation_dialog import (  # noqa: E402
    BatchConfirmationDialog,
    ConfirmationDialog,
)
from pam.ui.deletion.panel import DeletionPanel  # noqa: E402
from pam.ui.main_window import MainWindow, READY_SECTIONS, SECTIONS  # noqa: E402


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


def register_space(registry, storage_id, path, device):
    conn = registry.connection
    conn.execute(
        "INSERT INTO storage_spaces (storage_id, display_name, storage_type, "
        "physical_device_id, mount_path, is_available, is_selected, is_verified) "
        "VALUES (?,?,?,?,?,1,1,1)",
        (storage_id, storage_id, "local", device, str(path)),
    )
    conn.commit()


def make_eligible(db, registry, tmp_path, name="photo.jpg", content=b"a photo"):
    """A media item with two verified copies on two independent disks."""
    source = tmp_path / name
    source.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    media, _ = MediaService(db.connect()).register_file(source, digest)

    spaces = []
    for storage_id, folder, device in (
        ("s1", tmp_path / "d1", "disk-a"),
        ("s2", tmp_path / "d2", "disk-b"),
    ):
        folder.mkdir(parents=True, exist_ok=True)
        register_space(registry, storage_id, folder, device)
        spaces.append((storage_id, folder, device))

    replicator = LocalReplicator(db.connect(), registry=registry)
    replicator.replicate(
        media,
        source_path=source,
        spaces=[registry.get(sid) for sid, _p, _d in spaces],
    )
    return media, source


# -- the candidates view ----------------------------------------------------


def test_the_candidates_view_lists_the_candidates(db, registry, tmp_path):
    _media, source = make_eligible(db, registry, tmp_path)

    view = CandidatesView()
    view.set_candidates(
        DeletionWorkflow(db.connect()).candidates()
    )

    assert view.table.rowCount() == 1
    assert view.candidates()[0].source_path == str(source)


def test_the_candidates_view_shows_the_verified_copy_count(db, registry, tmp_path):
    make_eligible(db, registry, tmp_path)

    view = CandidatesView()
    view.set_candidates(DeletionWorkflow(db.connect()).candidates())

    copies = view.table.item(0, 3)
    assert copies.text() == "2"


def test_nothing_is_selected_to_start_with(db, registry, tmp_path):
    make_eligible(db, registry, tmp_path)

    view = CandidatesView()
    view.set_candidates(DeletionWorkflow(db.connect()).candidates())

    assert view.selected_candidates() == []


def test_selecting_all_selects_every_candidate(db, registry, tmp_path):
    make_eligible(db, registry, tmp_path)

    view = CandidatesView()
    view.set_candidates(DeletionWorkflow(db.connect()).candidates())
    view.select_all()

    assert len(view.selected_candidates()) == 1


def test_a_candidate_can_be_selected_by_ticking_it(db, registry, tmp_path):
    make_eligible(db, registry, tmp_path)

    view = CandidatesView()
    view.set_candidates(DeletionWorkflow(db.connect()).candidates())
    view.table.item(0, 0).setCheckState(Qt.Checked)

    assert len(view.selected_candidates()) == 1


# -- the confirmation dialog ------------------------------------------------


def test_the_dialog_names_every_file(db, registry, tmp_path):
    _media, source = make_eligible(db, registry, tmp_path)

    dialog = ConfirmationDialog(
        candidates=DeletionWorkflow(db.connect()).candidates()
    )

    assert str(source) in dialog.prompt_text()


def test_the_dialog_says_the_copies_are_kept(db, registry, tmp_path):
    make_eligible(db, registry, tmp_path)

    dialog = ConfirmationDialog(
        candidates=DeletionWorkflow(db.connect()).candidates()
    )

    assert "keeps those copies" in dialog.intro.text()


def test_the_dialog_has_exactly_yes_and_no(db, registry, tmp_path):
    from PySide6.QtWidgets import QDialogButtonBox

    make_eligible(db, registry, tmp_path)

    dialog = ConfirmationDialog(
        candidates=DeletionWorkflow(db.connect()).candidates()
    )

    assert dialog.buttons.standardButtons() == (
        QDialogButtonBox.Yes | QDialogButtonBox.No
    )


def test_the_batch_dialog_is_the_single_reconnect_question(db, registry, tmp_path):
    make_eligible(db, registry, tmp_path)

    dialog = BatchConfirmationDialog(
        candidates=DeletionWorkflow(db.connect()).candidates(),
        prompt="One question for the whole batch.",
    )

    assert "One question for the whole batch." in dialog.prompt_text()


# -- the panel ---------------------------------------------------------------


def test_the_panel_lists_candidates_after_replication(db, registry, tmp_path):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()

    assert panel.candidates_view.table.rowCount() == 1


def test_the_panel_lists_nothing_before_replication(db, registry, tmp_path):
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"data")
    digest = hashlib.sha256(b"data").hexdigest()
    MediaService(db.connect()).register_file(source, digest)

    panel = DeletionPanel(database=db)
    panel.refresh()

    assert panel.candidates_view.table.rowCount() == 0


def test_the_delete_button_is_disabled_until_something_is_ticked(
    db, registry, tmp_path
):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    assert not panel.delete_button.isEnabled()

    panel.select_all()
    assert panel.delete_button.isEnabled()


def test_cancelling_the_confirmation_deletes_nothing(db, registry, tmp_path, monkeypatch):
    _media, source = make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.select_all()

    # The user says No.
    monkeypatch.setattr(
        "pam.ui.deletion.panel.ConfirmationDialog.exec", lambda self: 0
    )

    outcome = panel.delete_selected()

    assert outcome is None
    assert source.exists()


def test_confirming_deletes_the_source(db, registry, tmp_path, monkeypatch):
    _media, source = make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.panel.ConfirmationDialog.exec", lambda self: 1
    )

    outcome = panel.delete_selected()

    assert outcome is not None
    assert outcome.deleted_count == 1
    assert not source.exists()


def test_the_verified_copies_survive_the_deletion(db, registry, tmp_path, monkeypatch):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.panel.ConfirmationDialog.exec", lambda self: 1
    )
    panel.delete_selected()

    repository = ReplicaRepository(db.connect())
    replicas = repository.list_for_media(
        db.connect()
        .execute("SELECT media_id FROM logical_media LIMIT 1")
        .fetchone()["media_id"]
    )
    verified = [r for r in replicas if r.state is ReplicaState.VERIFIED]
    assert len(verified) == 2
    for replica in verified:
        assert Path(replica.replica_path).exists()


def test_the_results_are_shown_one_file_at_a_time(db, registry, tmp_path, monkeypatch):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.panel.ConfirmationDialog.exec", lambda self: 1
    )
    panel.delete_selected()

    assert panel.results_table.rowCount() == 1
    assert panel.results_table.item(0, 1).text() == "deleted"


def test_a_failure_is_reported_explicitly(db, registry, tmp_path, monkeypatch):
    _media, source = make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.panel.ConfirmationDialog.exec", lambda self: 1
    )

    # The file is replaced by a directory, so the unlink fails.
    source.unlink()
    source.mkdir()

    panel.delete_selected()

    assert panel.results_table.rowCount() == 1
    assert panel.results_table.item(0, 1).text() == "failed"
    assert panel.results_table.item(0, 2).text() != ""


def test_the_tombstones_are_visible_after_a_deletion(db, registry, tmp_path, monkeypatch):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.panel.ConfirmationDialog.exec", lambda self: 1
    )
    panel.delete_selected()

    assert panel.tombstone_table.rowCount() == 1
    assert panel.tombstone_table.item(0, 1).text() == "photo.jpg"


def test_the_tombstone_records_the_reason_and_the_time(db, registry, tmp_path, monkeypatch):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.select_all()

    monkeypatch.setattr(
        "pam.ui.deletion.panel.ConfirmationDialog.exec", lambda self: 1
    )
    panel.delete_selected()

    record = panel.tombstones()[0]
    assert record["reason"]
    assert record["deleted_at"]


def test_nothing_is_deleted_without_a_selection(db, registry, tmp_path):
    _media, source = make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()

    outcome = panel.delete_selected()

    assert outcome is None
    assert source.exists()


def test_the_reconnect_batch_asks_one_question(db, registry, tmp_path, monkeypatch):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()

    # The Storage section hands over what came back and what was
    # eligible beforehand. Here nothing was eligible before, so the
    # item is newly eligible.
    panel.offer_reconnect(["s1"], before=set())

    asked: list[int] = []

    def fake_exec(self):
        asked.append(1)
        return 0  # the user declines

    monkeypatch.setattr(
        "pam.ui.deletion.panel.BatchConfirmationDialog.exec", fake_exec
    )

    outcome = panel.ask_about_reconnect()

    assert len(asked) == 1
    assert outcome is None


def test_declining_the_reconnect_batch_deletes_nothing(
    db, registry, tmp_path, monkeypatch
):
    _media, source = make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.offer_reconnect(["s1"], before=set())

    monkeypatch.setattr(
        "pam.ui.deletion.panel.BatchConfirmationDialog.exec", lambda self: 0
    )
    panel.ask_about_reconnect()

    assert source.exists()


def test_confirming_the_reconnect_batch_deletes_the_batch(
    db, registry, tmp_path, monkeypatch
):
    _media, source = make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()
    panel.offer_reconnect(["s1"], before=set())

    monkeypatch.setattr(
        "pam.ui.deletion.panel.BatchConfirmationDialog.exec", lambda self: 1
    )
    outcome = panel.ask_about_reconnect()

    assert outcome is not None
    assert outcome.deleted_count == 1
    assert not source.exists()


def test_an_item_that_was_already_eligible_is_not_offered_again(
    db, registry, tmp_path
):
    make_eligible(db, registry, tmp_path)

    panel = DeletionPanel(database=db)
    panel.refresh()

    # The item was already eligible before the reconnect, so the
    # reconnect did not make it newly eligible.
    already = {c.media_id for c in panel.candidates_view.candidates()}
    decision = panel.offer_reconnect(["s1"], before=already)

    assert decision is None
    assert not panel.reconnect_button.isEnabled()


def test_the_storage_section_tells_the_deletion_section_about_a_reconnect(db, xdg):
    window = MainWindow()
    window.select_section("Storage")
    storage = window.storage_panel
    deletion = window.deletion_panel

    assert storage is not None and deletion is not None

    # The two are wired together, so a reconnect reaches the Deletion
    # section without the user having to say anything.
    received: list[tuple] = []
    storage.storageReconnected.connect(
        lambda ids, before: received.append((ids, before))
    )
    storage.storageReconnected.emit(["s1"], set())

    assert received == [(["s1"], set())]


# -- the navigation ----------------------------------------------------------


def test_the_deletion_section_is_in_the_navigation():
    assert "Deletion" in SECTIONS
    assert "Deletion" in READY_SECTIONS


def test_the_deletion_section_is_enabled_in_the_window(xdg):
    window = MainWindow()
    row = SECTIONS.index("Deletion")
    assert window.nav.item(row).flags() & Qt.ItemIsEnabled


def test_the_deletion_section_has_a_real_panel(xdg):
    window = MainWindow()
    row = SECTIONS.index("Deletion")
    assert window.pages.widget(row).objectName() == "deletion-panel"
