"""The dialog that asks the user to confirm a deletion.

Deletion is the one operation in PAM that destroys something the user
owns and cannot be undone from the archive alone, so the confirmation
is built to be an *informed* decision rather than a reflex one.

What the dialog says:

* **How many files** are about to be removed.
* **Every path**, one per line, so the user can see exactly what is
  going. A count alone ("12 files") is not enough to confirm anything.
* **Why it is safe** — that each has two verified copies on independent
  devices, and that the archive keeps those copies.
* **The rule is re-checked** — the user is told that a disk that
  disappeared since the review will stop the deletion, so they know the
  confirmation is not the last check.

The dialog has exactly two answers: Yes and No. There is no "delete
the checked ones only" shortcut here — that is what the tick boxes in
the candidates table are for, and the dialog only asks about the files
the user has already chosen.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
)

from pam.deletion.eligibility import DeletionCandidate

logger = logging.getLogger(__name__)


class ConfirmationDialog(QDialog):
    """Asks the user to confirm a batch of source deletions."""

    def __init__(
        self,
        candidates: list[DeletionCandidate] | None = None,
        prompt: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self._candidates = list(candidates or [])
        self._prompt = prompt

        self.setObjectName("deletion-confirmation-dialog")
        self.setWindowTitle("Confirm deletion")
        self.setModal(True)
        self.setMinimumWidth(560)

        self.intro = QLabel()
        self.intro.setObjectName("confirmation-intro")
        self.intro.setWordWrap(True)

        self.details = QPlainTextEdit()
        self.details.setObjectName("confirmation-details")
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(220)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.Yes | QDialogButtonBox.No, parent=self
        )
        self.buttons.setObjectName("confirmation-buttons")
        self.buttons.button(QDialogButtonBox.Yes).setText("Delete these sources")
        self.buttons.button(QDialogButtonBox.No).setText("Cancel")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addWidget(self.details)
        layout.addWidget(self.buttons)

        self._fill()

    # -- filling the dialog ----------------------------------------------

    def _fill(self) -> None:
        """Put the candidate list into the dialog."""
        if self._prompt:
            self.intro.setText(self._prompt)
            self.details.setPlainText(self._prompt)
            return

        count = len(self._candidates)
        if count == 0:
            self.intro.setText("There is nothing to delete.")
            self.details.setPlainText("")
            return

        self.intro.setText(
            f"{count} source file(s) will be removed. Each one has two "
            "verified copies on independent devices, and the archive "
            "keeps those copies. The rule is re-checked at the moment "
            "of deletion, so a disk that has disappeared will stop it."
        )

        lines = []
        for candidate in self._candidates:
            lines.append(candidate.source_path)
            if candidate.detail:
                lines.append(f"    ({candidate.detail})")
        self.details.setPlainText("\n".join(lines))

    # -- reading ---------------------------------------------------------

    def candidates(self) -> list[DeletionCandidate]:
        """The candidates the dialog is asking about."""
        return list(self._candidates)

    def prompt_text(self) -> str:
        """The text the user was shown."""
        return self.details.toPlainText()

    def confirmed(self) -> bool:
        """True when the user answered Yes."""
        return self.result() == QDialog.Accepted


class BatchConfirmationDialog(ConfirmationDialog):
    """The single Yes/No dialog a reconnect-triggered batch gets.

    The reconnect case is different from the ordinary one: the user
    asked for **one** question for the whole batch, not one per file.
    This dialog is that one question, and it says so.
    """

    def __init__(
        self,
        candidates: list[DeletionCandidate] | None = None,
        prompt: str = "",
        parent=None,
    ):
        super().__init__(candidates=candidates, prompt=prompt, parent=parent)
        self.setObjectName("deletion-batch-confirmation-dialog")
        self.setWindowTitle("Confirm the reconnected batch")
