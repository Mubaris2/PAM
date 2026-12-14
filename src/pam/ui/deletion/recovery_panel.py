"""The Recovery panel: restoring copies the archive has lost.

When a disk fails, a cable is pulled, or a file is damaged, the archive
loses a copy. This panel is where the user puts that right.

The rules that shape the screen:

**Only real trouble is shown.** An item appears here when it has fewer
than two verified copies on independent devices — the state the archive
is actually in trouble in. An item with three healthy copies is not
listed, because there is nothing for the user to do about it.

**The current state is shown, not just a verdict.** Every row says what
is broken (corrupted or missing), where it is broken, how many verified
copies are left, and which healthy copy would be used to restore it.
The user is deciding about a specific file, so the file's situation has
to be on screen.

**Nothing is overwritten without an explicit confirmation.** Restoring
means replacing a file on a storage space. The user ticks the items,
the dialog names every broken path and every source, and only a "Yes"
starts the work.

**A corrupted copy is never silently treated as healthy.** The restored
bytes are re-hashed against the logical media's content hash, and only
an exact match returns the replica to `verified`. A copy that does not
match comes back `corrupted`, and the result says so.

**The work is tracked as jobs.** Recovery is critical work — the archive
is in trouble while it is outstanding — so it is queued at the critical
priority. The panel shows each item's job and its progress, and the
results are reported one file at a time.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.replication.recovery import RecoveryOutcome, RecoveryStatus
from pam.replication.recovery_workflow import (
    RecoveryItem,
    RecoveryJobState,
    RecoveryWorkflow,
)

logger = logging.getLogger(__name__)


#: How each recovery outcome is worded for the user.
RESULT_LABELS = {
    RecoveryStatus.RESTORED: "restored and verified",
    RecoveryStatus.FAILED: "failed",
    RecoveryStatus.NO_SOURCE: "no source available",
    RecoveryStatus.STORAGE_UNAVAILABLE: "storage space not present",
    RecoveryStatus.NOT_CONFIRMED: "not confirmed",
    RecoveryStatus.ALREADY_HEALTHY: "already healthy",
}


class RecoveryPanel(QWidget):
    """The recovery screen."""

    #: Emitted with the number of copies restored and verified.
    recoveryCompleted = Signal(int)

    #: Emitted with the number of copies that failed to restore.
    recoveryFailed = Signal(int)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        workflow: RecoveryWorkflow | None = None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()
        self.workflow = workflow or RecoveryWorkflow(self.db_connection)

        self._items: list[RecoveryItem] = []

        self._build()

    # -- layout ----------------------------------------------------------

    def _build(self) -> None:
        self.intro = QLabel(
            "These items have lost a copy, so the archive no longer holds "
            "two verified copies on two independent devices. Restoring "
            "re-copies from a verified copy and re-hashes the result; a "
            "copy that does not match is left corrupted, never called "
            "healthy."
        )
        self.intro.setObjectName("recovery-intro")
        self.intro.setWordWrap(True)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("recovery-refresh")
        self.refresh_button.clicked.connect(self.refresh)

        self.select_all_button = QPushButton("Select all")
        self.select_all_button.setObjectName("recovery-select-all")
        self.select_all_button.clicked.connect(self.select_all)

        self.recover_button = QPushButton("Recover selected…")
        self.recover_button.setObjectName("recovery-recover")
        self.recover_button.setToolTip(
            "Restore the ticked copies from a verified source. The broken "
            "copy is replaced and the result is re-hashed."
        )
        self.recover_button.setEnabled(False)
        self.recover_button.clicked.connect(self.recover_selected)

        self.table = QTableWidget(0, 7)
        self.table.setObjectName("recovery-table")
        self.table.setHorizontalHeaderLabels(
            [
                "Recover",
                "File",
                "Broken copy",
                "What is wrong",
                "Verified copies left",
                "Restore from",
                "Job",
            ]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.Stretch)
        header.setSectionResizeMode(6, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.itemChanged.connect(self._on_item_changed)

        self.results_table = QTableWidget(0, 5)
        self.results_table.setObjectName("recovery-results-table")
        self.results_table.setHorizontalHeaderLabels(
            ["Copy", "Result", "Detail", "Source used", "Verified copies now"]
        )
        self.results_table.verticalHeader().setVisible(False)
        header = self.results_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        for column in (3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeToContents)
        self.results_table.setEditTriggers(QAbstractItemView.NoEditTriggers)

        self.status = QLabel("Choose Refresh to look for broken copies.")
        self.status.setObjectName("recovery-status")
        self.status.setWordWrap(True)

        toolbar = QHBoxLayout()
        toolbar.addWidget(self.refresh_button)
        toolbar.addWidget(self.select_all_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self.recover_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addLayout(toolbar)
        layout.addWidget(self.table, 1)
        layout.addWidget(QLabel("Results"))
        layout.addWidget(self.results_table, 1)
        layout.addWidget(self.status)
        self.setObjectName("recovery-panel")

    # -- entering the section --------------------------------------------

    def on_enter(self) -> None:
        """Refresh when the user arrives.

        The list depends on what the integrity scanner has found, so it
        is looked at again every time rather than being left stale.
        """
        self.refresh()

    def refresh(self) -> str:
        """Look for broken copies again."""
        report = self.workflow.report()
        self._items = list(report.items)
        self._fill_table()

        message = (
            f"{len(report.items)} item(s) can be recovered; "
            f"{len(report.unrecoverable)} item(s) have no healthy source."
        )
        self.status.setText(message)
        return message

    def _fill_table(self) -> None:
        """Put the items into the table."""
        self.table.blockSignals(True)
        self.table.setRowCount(0)

        for item in self._items:
            row = self.table.rowCount()
            self.table.insertRow(row)

            check = QTableWidgetItem("")
            check.setFlags(
                Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable
            )
            check.setCheckState(Qt.Unchecked)
            self.table.setItem(row, 0, check)

            self.table.setItem(row, 1, QTableWidgetItem(item.filename))

            broken = QTableWidgetItem(item.broken_path)
            broken.setToolTip(item.broken_path)
            self.table.setItem(row, 2, broken)

            self.table.setItem(row, 3, QTableWidgetItem(item.state_label))

            count = QTableWidgetItem(str(item.verified_count))
            count.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            count.setToolTip(
                "Verified copies on independent devices. The archive needs "
                "two of them to be safe."
            )
            self.table.setItem(row, 4, count)

            source = QTableWidgetItem(item.source_path)
            source.setToolTip(item.source_path)
            self.table.setItem(row, 5, source)

            job = self.workflow.job_for(item.media_id, item.broken_storage_id)
            state = self.workflow.job_state(job)
            current, total = self.workflow.progress_of(job)
            if job is None:
                job_text = "not started"
            elif state is RecoveryJobState.SUCCEEDED:
                job_text = "done"
            else:
                job_text = f"{state.value} ({current}/{total})"
            self.table.setItem(row, 6, QTableWidgetItem(job_text))

        self.table.blockSignals(False)
        self._update_button()

    def _update_button(self) -> None:
        """The recover button is only live when something is ticked."""
        self.recover_button.setEnabled(bool(self.selected_items()))

    def _on_item_changed(self, _item) -> None:
        """A tick was changed."""
        self._update_button()

    def select_all(self) -> None:
        """Tick every recoverable item."""
        for row in range(self.table.rowCount()):
            item = self.table.item(row, 0)
            if item is not None:
                item.setCheckState(Qt.Checked)
        self._update_button()

    def select_only(self, media_ids: list[str]) -> list[RecoveryItem]:
        """Tick only the named items, and untick everything else.

        This is what the user gets when they work through a list one
        item at a time, and it is how a caller narrows the selection to
        a particular subset without touching the rest.
        """
        wanted = set(media_ids)
        chosen: list[RecoveryItem] = []

        for row, item in enumerate(self._items):
            cell = self.table.item(row, 0)
            if cell is None:
                continue
            if item.media_id in wanted:
                cell.setCheckState(Qt.Checked)
                chosen.append(item)
            else:
                cell.setCheckState(Qt.Unchecked)

        self._update_button()
        return chosen

    # -- reading ---------------------------------------------------------

    def items(self) -> list[RecoveryItem]:
        """The items currently shown."""
        return list(self._items)

    def selected_items(self) -> list[RecoveryItem]:
        """The items the user has ticked.

        An empty list means nothing is selected, and nothing will be
        restored.
        """
        chosen: list[RecoveryItem] = []
        for row, item in enumerate(self._items):
            cell = self.table.item(row, 0)
            if cell is not None and cell.checkState() == Qt.Checked:
                chosen.append(item)
        return chosen

    # -- recovering --------------------------------------------------------

    def recover_selected(
        self, items: list[RecoveryItem] | None = None
    ) -> RecoveryOutcome | None:
        """Ask for confirmation and restore what the user approved.

        The items default to the ticked rows. When the user says no, or
        closes the dialog, **nothing** is restored and ``None`` is
        returned.
        """
        chosen = items if items is not None else self.selected_items()
        if not chosen:
            self.status.setText("Nothing is selected, so nothing was recovered.")
            return None

        dialog = RecoveryConfirmationDialog(
            items=chosen,
            prompt=self.workflow.request_confirmation(chosen),
            parent=self,
        )
        if not dialog.exec():
            self.status.setText(
                "The recovery was cancelled. No copy was overwritten."
            )
            return None

        # The jobs are the persistent record of the work, and they are
        # queued at the critical priority because the archive is in
        # trouble while this is outstanding.
        job_ids = self.workflow.create_recovery_jobs(chosen)

        outcome = self.workflow.recover(items=chosen, confirmed=True)
        self._show_outcome(outcome, job_ids)
        return outcome

    def _show_outcome(self, outcome: RecoveryOutcome, job_ids: list[str]) -> None:
        """Show what happened, one copy at a time."""
        self.results_table.setRowCount(0)
        for result in outcome.results:
            row = self.results_table.rowCount()
            self.results_table.insertRow(row)

            copy_item = QTableWidgetItem(result.replica_path)
            copy_item.setToolTip(result.replica_path)
            self.results_table.setItem(row, 0, copy_item)

            self.results_table.setItem(
                row,
                1,
                QTableWidgetItem(
                    RESULT_LABELS.get(result.status, result.status.value)
                ),
            )

            detail = QTableWidgetItem(result.detail or "")
            detail.setToolTip(result.detail or "")
            self.results_table.setItem(row, 2, detail)

            source = QTableWidgetItem(result.source_path)
            source.setToolTip(result.source_path)
            self.results_table.setItem(row, 3, source)

            now = self.workflow.recovery.restored_count_for(result.media_id)
            count = QTableWidgetItem(str(now))
            count.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.results_table.setItem(row, 4, count)

        self.refresh()

        message = outcome.summary()
        if job_ids:
            message += f" {len(job_ids)} job(s) recorded."
        self.status.setText(message)
        self.recoveryCompleted.emit(outcome.restored_count)
        self.recoveryFailed.emit(outcome.failed_count)

    def results(self) -> list[tuple[str, str]]:
        """The results of the last recovery, as plain data."""
        rows: list[tuple[str, str]] = []
        for row in range(self.results_table.rowCount()):
            copy_item = self.results_table.item(row, 0)
            result_item = self.results_table.item(row, 1)
            if copy_item is None or result_item is None:
                continue
            rows.append((copy_item.text(), result_item.text()))
        return rows


class RecoveryConfirmationDialog(QDialog):
    """Asks the user to confirm a recovery.

    Restoring a copy means **overwriting a file on a storage space**, so
    the dialog names every broken path and every source it would be
    restored from. The answer is Yes or No, and a No changes nothing.
    """

    def __init__(self, items: list[RecoveryItem] | None = None, prompt: str = "", parent=None):
        super().__init__(parent)
        self._items = list(items or [])
        self._prompt = prompt

        self.setObjectName("recovery-confirmation-dialog")
        self.setWindowTitle("Confirm recovery")
        self.setModal(True)
        self.setMinimumWidth(560)

        self.intro = QLabel(
            "The broken copies below will be overwritten with a verified "
            "copy from the source shown. The result is re-hashed; a copy "
            "that does not match is left corrupted, never called healthy."
        )
        self.intro.setObjectName("recovery-confirmation-intro")
        self.intro.setWordWrap(True)

        self.details = QPlainTextEdit()
        self.details.setObjectName("recovery-confirmation-details")
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(220)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.Yes | QDialogButtonBox.No, parent=self
        )
        self.buttons.setObjectName("recovery-confirmation-buttons")
        self.buttons.button(QDialogButtonBox.Yes).setText("Recover these copies")
        self.buttons.button(QDialogButtonBox.No).setText("Cancel")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addWidget(self.details)
        layout.addWidget(self.buttons)

        self._fill()

    def _fill(self) -> None:
        """Put the item list into the dialog."""
        if self._prompt:
            self.details.setPlainText(self._prompt)
            return

        lines: list[str] = []
        for item in self._items:
            lines.append(item.broken_path)
            lines.append(
                f"    ({item.detail}; restored from {item.source_path})"
            )
        self.details.setPlainText("\n".join(lines))

    def items(self) -> list[RecoveryItem]:
        """The items the dialog is asking about."""
        return list(self._items)

    def prompt_text(self) -> str:
        """The text the user was shown."""
        return self.details.toPlainText()


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database
