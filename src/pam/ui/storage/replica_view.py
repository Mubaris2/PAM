"""The replica view: what copies live on one storage space.

When the user picks a registered space, this shows the replicas it
holds — one row per physical copy — with the state that decides whether
the copy counts. The wording matters here more than anywhere else in the
application, because this is the screen where the user checks whether
their archive is still safe:

* **verified** — the copy was re-hashed against the original and
  matches. This is the only state that counts toward the two-copy rule.
* **copied_unverified** — the bytes were written but not re-hashed yet.
  It is *not* evidence of anything.
* **missing** — the file is not there.
* **corrupted** — the file is there but holds the wrong bytes.

The view reads and reports. It never repairs, and it never deletes.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.replication.models import Replica
from pam.replication.state_machine import ReplicaState

logger = logging.getLogger(__name__)


#: How each state is worded for the user.
STATE_LABELS = {
    ReplicaState.PLANNED: "planned",
    ReplicaState.COPYING: "copying",
    ReplicaState.COPIED_UNVERIFIED: "copied, not yet verified",
    ReplicaState.VERIFIED: "verified",
    ReplicaState.MISSING: "missing",
    ReplicaState.CORRUPTED: "corrupted",
    ReplicaState.FAILED: "failed",
}

#: The colour each state is drawn in.
STATE_COLOURS = {
    ReplicaState.PLANNED: "#999999",
    ReplicaState.COPYING: "#999999",
    ReplicaState.COPIED_UNVERIFIED: "#f0a30a",
    ReplicaState.VERIFIED: "#4caf50",
    ReplicaState.MISSING: "#f0a30a",
    ReplicaState.CORRUPTED: "#e5484d",
    ReplicaState.FAILED: "#e5484d",
}


class ReplicaView(QWidget):
    """The list of replicas on one storage space."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._replicas: list[Replica] = []

        self.table = QTableWidget(0, 4)
        self.table.setObjectName("replica-table")
        self.table.setHorizontalHeaderLabels(["Media", "File", "State", "Checked"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)

        self.summary = QLabel("No storage space selected.")
        self.summary.setObjectName("replica-summary")
        self.summary.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(self.summary)
        self.setObjectName("replica-view")

    def set_replicas(self, replicas: list[Replica], space_name: str = "") -> None:
        """Show the replicas on one storage space."""
        self._replicas = list(replicas)
        self.table.setRowCount(0)

        for replica in self._replicas:
            row = self.table.rowCount()
            self.table.insertRow(row)

            self.table.setItem(row, 0, QTableWidgetItem(replica.media_id))

            path_item = QTableWidgetItem(Path(replica.replica_path).name)
            path_item.setToolTip(replica.replica_path)
            self.table.setItem(row, 1, path_item)

            state_item = QTableWidgetItem(
                STATE_LABELS.get(replica.state, replica.state.value)
            )
            state_item.setForeground(Qt.GlobalColor.darkGreen)
            state_item.setToolTip(replica.state_detail or "")
            self.table.setItem(row, 2, state_item)

            self.table.setItem(
                row, 3, QTableWidgetItem(replica.verified_at or "never")
            )

        verified = sum(
            1 for replica in self._replicas if replica.state is ReplicaState.VERIFIED
        )
        where = f" on {space_name}" if space_name else ""
        if self._replicas:
            self.summary.setText(
                f"{len(self._replicas)} replica(s){where}; {verified} verified. "
                "Only verified copies count toward the two-copy rule."
            )
        else:
            self.summary.setText(f"No replicas{where}.")

    def replicas(self) -> list[Replica]:
        """The replicas currently shown."""
        return list(self._replicas)

    def verified_count(self) -> int:
        """How many of the shown replicas are verified."""
        return sum(
            1 for replica in self._replicas if replica.state is ReplicaState.VERIFIED
        )
