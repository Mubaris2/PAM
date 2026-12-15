"""The Deletion section.

This is where the user removes their originals, and it is the screen
where the archive's central promise is kept or broken: **a source is
only removed once the archive holds two verified copies of it on two
independent devices.**

The screen is built around three ideas.

**Nothing is deleted without an explicit confirmation.** The candidates
are listed; the user ticks the ones they want gone; a dialog says
exactly what will be removed; and only a "Yes" deletes anything. A
"No" — or closing the window — leaves every file exactly where it was.

**The rule is re-checked at the moment of deletion.** The list was
built when the section was opened, and a disk can be unplugged between
then and the confirmation. The workflow re-checks each item immediately
before removing it, so a source whose second copy has gone is reported
as *not eligible* and is left alone.

**Every outcome is shown, one file at a time.** A deletion that partly
fails is a failure, and it is never hidden behind a single "done". The
results table says which file was removed, which failed, and why, and
the tombstones are shown beside it so the archive can still explain
what it deleted and when.

The section also offers the single Yes/No prompt that a reconnect
triggers: when a disk comes back and restores verified copies, the
batch that became newly eligible is presented as **one** decision, not
one question per file.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.deletion.eligibility import DeletionCandidate
from pam.deletion.reconnect import ReconnectDecision, ReconnectWorkflow
from pam.deletion.workflow import (
    DeletionOutcome,
    DeletionResult,
    DeletionStatus,
    DeletionWorkflow,
)
from pam.ui.deletion.candidates_view import CandidatesView
from pam.ui.deletion.confirmation_dialog import (
    BatchConfirmationDialog,
    ConfirmationDialog,
)
from pam.ui.deletion.recovery_panel import RecoveryPanel
from pam.replication.recovery_workflow import RecoveryWorkflow

logger = logging.getLogger(__name__)


#: How each deletion outcome is worded for the user.
RESULT_LABELS = {
    DeletionStatus.DELETED: "deleted",
    DeletionStatus.FAILED: "failed",
    DeletionStatus.SKIPPED: "skipped",
    DeletionStatus.NOT_ELIGIBLE: "not eligible any more",
    DeletionStatus.ALREADY_GONE: "already gone",
}


class DeletionPanel(QWidget):
    """The Deletion section."""

    #: Emitted with the number of files that were removed.
    deletionCompleted = Signal(int)

    #: Emitted with the number of files that failed.
    deletionFailed = Signal(int)

    #: Emitted with the number of copies restored by a recovery.
    recoveryCompleted = Signal(int)

    #: Emitted with the number of copies a recovery could not restore.
    recoveryFailed = Signal(int)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        workflow: DeletionWorkflow | None = None,
        reconnect: ReconnectWorkflow | None = None,
        recovery_workflow: "RecoveryWorkflow | None" = None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()
        self.workflow = workflow or DeletionWorkflow(self.db_connection)
        self.reconnect = reconnect or ReconnectWorkflow(
            self.db_connection, deletion=self.workflow
        )
        #: The recovery workflow. It shares this panel's connection, so
        #: a copy restored on the Recovery tab is immediately visible to
        #: the candidate list beside it.
        self.recovery_workflow = recovery_workflow or RecoveryWorkflow(
            self.db_connection
        )

        #: The reconnect decision waiting to be put to the user, if a
        #: storage space has come back and restored verified copies.
        self._pending_decision: ReconnectDecision | None = None

        self._build()

    # -- layout ----------------------------------------------------------

    def _build(self) -> None:
        self.intro = QLabel(
            "A source file may only be deleted once the archive holds two "
            "verified copies of it on two independent devices. Only the "
            "files you tick are considered, and nothing is removed until "
            "you confirm."
        )
        self.intro.setObjectName("deletion-intro")
        self.intro.setWordWrap(True)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("deletion-refresh")
        self.refresh_button.clicked.connect(self.refresh)

        self.select_all_button = QPushButton("Select all")
        self.select_all_button.setObjectName("deletion-select-all")
        self.select_all_button.clicked.connect(self.select_all)

        self.delete_button = QPushButton("Delete selected sources…")
        self.delete_button.setObjectName("deletion-delete-selected")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self.delete_selected)

        self.reconnect_button = QPushButton("Reconnected batch…")
        self.reconnect_button.setObjectName("deletion-reconnect-batch")
        self.reconnect_button.setToolTip(
            "Ask the one Yes/No question for the sources that became "
            "eligible after a storage space came back."
        )
        self.reconnect_button.clicked.connect(self.ask_about_reconnect)
        self.reconnect_button.setEnabled(False)

        self.candidates_view = CandidatesView()
        self.candidates_view.setObjectName("deletion-candidates")
        self.candidates_view.table.itemChanged.connect(self._on_item_changed)

        self.results_table = QTableWidget(0, 4)
        self.results_table.setObjectName("deletion-results-table")
        self.results_table.setHorizontalHeaderLabels(
            ["Source", "Result", "Detail", "Tombstone"]
        )
        self.results_table.verticalHeader().setVisible(False)
        header = self.results_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for column in (1, 2, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.results_table.setEditTriggers(QAbstractItemView.NoEditTriggers)

        self.tombstone_table = QTableWidget(0, 5)
        self.tombstone_table.setObjectName("deletion-tombstones-table")
        self.tombstone_table.setHorizontalHeaderLabels(
            ["Media", "File", "Source path", "Deleted at", "Reason"]
        )
        self.tombstone_table.verticalHeader().setVisible(False)
        header = self.tombstone_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.tombstone_table.setEditTriggers(QAbstractItemView.NoEditTriggers)

        self.status = QLabel("Choose Refresh to look for deletion candidates.")
        self.status.setObjectName("deletion-status")
        self.status.setWordWrap(True)

        toolbar = QHBoxLayout()
        toolbar.addWidget(self.refresh_button)
        toolbar.addWidget(self.select_all_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self.reconnect_button)
        toolbar.addWidget(self.delete_button)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("deletion-tabs")
        self.tabs.addTab(self.candidates_view, "Candidates")
        self.tabs.addTab(self.results_table, "Results")
        self.tabs.addTab(self.tombstone_table, "Tombstones")

        # Recovery lives here because it is the other half of the same
        # story: this section removes originals that are safely copied
        # elsewhere, and recovery puts back the copies that are not.
        self.recovery_panel = RecoveryPanel(
            database=self.database, workflow=self.recovery_workflow
        )
        self.recovery_panel.setObjectName("recovery-panel")
        self.recovery_panel.recoveryCompleted.connect(self._on_recovery_completed)
        self.recovery_panel.recoveryCompleted.connect(self.recoveryCompleted.emit)
        self.recovery_panel.recoveryFailed.connect(self.recoveryFailed.emit)
        self.tabs.addTab(self.recovery_panel, "Recovery")

        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addLayout(toolbar)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.status)
        self.setObjectName("deletion-panel")

    # -- entering the section --------------------------------------------

    def on_enter(self) -> None:
        """Refresh when the user arrives.

        The candidate list depends on what the replication jobs have
        done, so it is looked at again every time the section is
        opened rather than being left stale.
        """
        self.refresh()

    def refresh(self) -> str:
        """Look for candidates again, and show the tombstones."""
        report = self.workflow.report()
        self.candidates_view.set_candidates(report.eligible)
        self._refresh_tombstones()
        self._update_button()

        message = (
            f"{len(report.eligible)} candidate(s); "
            f"{len(report.not_eligible)} item(s) are not eligible yet."
        )
        self.status.setText(message)
        return message

    def _update_button(self) -> None:
        """The delete button is only live when something is ticked."""
        self.delete_button.setEnabled(bool(self.candidates_view.selected_candidates()))

    def _on_item_changed(self, _item) -> None:
        """A tick was changed."""
        self._update_button()

    def select_all(self) -> None:
        """Tick every candidate."""
        self.candidates_view.select_all()
        self._update_button()

    # -- deleting ---------------------------------------------------------

    def delete_selected(self, candidates: list[DeletionCandidate] | None = None) -> DeletionOutcome | None:
        """Ask for confirmation and delete what the user approved.

        The candidates default to the ticked rows. When the user says
        no, or closes the dialog, **nothing** is deleted and ``None`` is
        returned.
        """
        items = (
            candidates
            if candidates is not None
            else self.candidates_view.selected_candidates()
        )
        if not items:
            self.status.setText("Nothing is selected, so nothing was deleted.")
            return None

        dialog = ConfirmationDialog(
            candidates=items,
            prompt=self.workflow.request_confirmation(items),
            parent=self,
        )
        if not dialog.exec():
            self.status.setText(
                "The deletion was cancelled. No source file was removed."
            )
            return None

        outcome = self.workflow.delete(candidates=items, confirmed=True)
        self._show_outcome(outcome)
        return outcome

    def _show_outcome(self, outcome: DeletionOutcome) -> None:
        """Show what happened, one file at a time."""
        self.results_table.setRowCount(0)
        for result in outcome.results:
            row = self.results_table.rowCount()
            self.results_table.insertRow(row)

            self.results_table.setItem(
                row, 0, QTableWidgetItem(result.source_path)
            )
            self.results_table.setItem(
                row,
                1,
                QTableWidgetItem(RESULT_LABELS.get(result.status, result.status.value)),
            )
            detail = QTableWidgetItem(result.detail or "")
            detail.setToolTip(result.detail or "")
            self.results_table.setItem(row, 2, detail)
            self.results_table.setItem(
                row,
                3,
                QTableWidgetItem(
                    str(result.tombstone_id) if result.tombstone_id is not None else ""
                ),
            )

        self.tabs.setCurrentIndex(1)

        self._refresh_tombstones()
        self.refresh()

        self.status.setText(outcome.summary())
        self.deletionCompleted.emit(outcome.deleted_count)
        self.deletionFailed.emit(outcome.failed_count)

    def results(self) -> list[DeletionResult]:
        """The results of the last deletion, as plain data."""
        results: list[DeletionResult] = []
        for row in range(self.results_table.rowCount()):
            source = self.results_table.item(row, 0)
            result = self.results_table.item(row, 1)
            detail = self.results_table.item(row, 2)
            if source is None or result is None:
                continue
            results.append(
                DeletionResult(
                    media_id="",
                    source_path=source.text(),
                    status=DeletionStatus(result.text()),
                    detail=detail.text() if detail is not None else "",
                )
            )
        return results

    # -- the reconnect batch ----------------------------------------------

    def offer_reconnect(
        self, storage_ids: list[str], before: set[str] | None = None
    ) -> ReconnectDecision | None:
        """Take note of a reconnect and offer the batch it restored.

        The Storage section is what notices that a disk has come back,
        so it is also what knows which items were eligible *before* the
        reconnect. The Deletion section cannot work that out on its
        own — by the time it looks, the copies are already restored.

        So the Storage section hands over the storage ids that came
        back and the set of media ids that were eligible beforehand,
        and this builds the single decision from them.
        """
        decision = self.reconnect.prepare(storage_ids, before=before)
        if decision.is_empty:
            self._pending_decision = None
            self.reconnect_button.setEnabled(False)
            self.status.setText(decision.prompt)
            return None

        self._pending_decision = decision
        self.reconnect_button.setEnabled(True)
        self.status.setText(
            f"{decision.count} source file(s) became eligible after "
            "reconnecting. Ask about the batch when you are ready."
        )
        return decision

    def ask_about_reconnect(
        self, storage_ids: list[str] | None = None
    ) -> DeletionOutcome | None:
        """Ask the **one** question for the reconnected batch.

        The user asked for one Yes/No prompt for the whole batch, so
        this builds a single decision and asks it once. Declining
        deletes nothing.
        """
        decision = self._pending_decision
        if decision is None:
            decision = self.reconnect.prepare(
                storage_ids or [], before=self._eligible_ids()
            )

        if decision.is_empty:
            self.status.setText(decision.prompt)
            return None

        dialog = BatchConfirmationDialog(
            candidates=decision.candidates,
            prompt=decision.prompt,
            parent=self,
        )
        if not dialog.exec():
            self.status.setText(
                "The reconnected batch was declined. No source file was removed."
            )
            self._pending_decision = None
            self.reconnect_button.setEnabled(False)
            return None

        outcome = self.reconnect.confirm(decision, confirmed=True)
        self._pending_decision = None
        self.reconnect_button.setEnabled(False)
        if outcome is not None:
            self._show_outcome(outcome)
        return outcome

    def _eligible_ids(self) -> set[str]:
        """The media ids that are currently eligible."""
        return {c.media_id for c in self.workflow.candidates()}

    # -- the recovery tab --------------------------------------------------

    def _on_recovery_completed(self, count: int) -> None:
        """A recovery restored some copies.

        The candidate list depends on how many verified copies exist,
        so it is looked at again: a restored copy may have made a source
        eligible for deletion.
        """
        self.refresh()
        if count:
            self.status.setText(
                f"{count} cop(y) restored and verified. The candidate list "
                "has been refreshed."
            )

    # -- the tombstones ----------------------------------------------------

    def _refresh_tombstones(self) -> None:
        """Show the deletion records."""
        rows = self.workflow.tombstones()
        self.tombstone_table.setRowCount(0)
        for record in rows:
            row = self.tombstone_table.rowCount()
            self.tombstone_table.insertRow(row)
            self.tombstone_table.setItem(
                row, 0, QTableWidgetItem(str(record.get("media_id", "")))
            )
            self.tombstone_table.setItem(
                row, 1, QTableWidgetItem(str(record.get("original_filename", "")))
            )
            path_item = QTableWidgetItem(
                str(record.get("original_source_path", ""))
            )
            path_item.setToolTip(str(record.get("original_source_path", "")))
            self.tombstone_table.setItem(row, 2, path_item)
            self.tombstone_table.setItem(
                row, 3, QTableWidgetItem(str(record.get("deleted_at", "")))
            )
            self.tombstone_table.setItem(
                row, 4, QTableWidgetItem(str(record.get("reason", "")))
            )

    def tombstones(self) -> list[dict]:
        """The deletion records, newest first."""
        return self.workflow.tombstones()


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database
