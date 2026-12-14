"""The portable catalogue panel.

This is where the user makes an encrypted, self-contained package that
can be carried to another computer, and where they open one again.

**Making a package.** The user picks the package file, types a
password twice, and PAM builds a catalogue of the currently selected
items and encrypts it. The password is never written anywhere: it
derives a key, the key decrypts the package, and the password itself
goes out of memory when the panel is closed.

**Opening a package.** The user picks a package and types the password.
The panel shows the catalogue's contents — the thumbnails and the
metadata — without needing the archive, the database, or PAM's
installation. That independence is the whole point of the feature.

**One unlock per session.** Once a package is open, it stays open. The
user is not asked for the password again for that package, and the
package can be locked explicitly.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.catalogue.encryption import password_strength
from pam.catalogue.portable import (
    PACKAGE_SUFFIX,
    PortableCatalogueSession,
    PortableError,
)
from pam.catalogue.viewer import CatalogueEntry, PortableViewer

logger = logging.getLogger(__name__)


class PortableCataloguePanel(QWidget):
    """The portable catalogue panel: make a package, or open one."""

    def __init__(
        self,
        session: PortableCatalogueSession | None = None,
        viewer: PortableViewer | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.session = session or PortableCatalogueSession()
        self.viewer = viewer or PortableViewer()
        self._entries: list[CatalogueEntry] = []

        self._build()

    # -- building ----------------------------------------------------------

    def _build(self) -> None:
        self.status = QLabel("Choose a package to make, or one to open.")
        self.status.setObjectName("portable-status")
        self.status.setWordWrap(True)

        # -- making a package ----------------------------------------------

        self.create_group = QGroupBox("Create a portable catalogue")
        self.create_group.setObjectName("portable-create")

        self.create_path_edit = QLineEdit()
        self.create_path_edit.setObjectName("portable-create-path")
        self.create_path_edit.setPlaceholderText("Where should the package be written?")

        self.create_browse_button = QPushButton("Browse…")
        self.create_browse_button.setObjectName("portable-create-browse")
        self.create_browse_button.clicked.connect(self.choose_create_path)

        self.password_edit = QLineEdit()
        self.password_edit.setObjectName("portable-password")
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("Password")

        self.confirm_edit = QLineEdit()
        self.confirm_edit.setObjectName("portable-password-confirm")
        self.confirm_edit.setEchoMode(QLineEdit.Password)
        self.confirm_edit.setPlaceholderText("Repeat the password")

        self.password_hint = QLabel("")
        self.password_hint.setObjectName("portable-password-hint")
        self.password_edit.textChanged.connect(self._update_password_hint)

        self.create_button = QPushButton("Create portable catalogue")
        self.create_button.setObjectName("portable-create-button")
        self.create_button.setEnabled(False)
        self.create_button.clicked.connect(self.create_package)

        create_form = QFormLayout()
        create_form.addRow("Package file:", self.create_path_edit)
        create_form.addRow("", self.create_browse_button)
        create_form.addRow("Password:", self.password_edit)
        create_form.addRow("Repeat:", self.confirm_edit)
        create_form.addRow("", self.password_hint)

        create_layout = QVBoxLayout(self.create_group)
        create_layout.addLayout(create_form)
        create_layout.addWidget(self.create_button)

        # -- opening a package ---------------------------------------------

        self.open_group = QGroupBox("Open a portable catalogue")
        self.open_group.setObjectName("portable-open")

        self.open_path_edit = QLineEdit()
        self.open_path_edit.setObjectName("portable-open-path")
        self.open_path_edit.setPlaceholderText("The package to open")

        self.open_browse_button = QPushButton("Browse…")
        self.open_browse_button.setObjectName("portable-open-browse")
        self.open_browse_button.clicked.connect(self.choose_open_path)

        self.open_password_edit = QLineEdit()
        self.open_password_edit.setObjectName("portable-open-password")
        self.open_password_edit.setEchoMode(QLineEdit.Password)
        self.open_password_edit.setPlaceholderText("Password")

        self.open_button = QPushButton("Open")
        self.open_button.setObjectName("portable-open-button")
        self.open_button.clicked.connect(self.open_package)

        self.lock_button = QPushButton("Lock")
        self.lock_button.setObjectName("portable-lock-button")
        self.lock_button.setEnabled(False)
        self.lock_button.clicked.connect(self.lock_package)

        open_form = QFormLayout()
        open_form.addRow("Package file:", self.open_path_edit)
        open_form.addRow("", self.open_browse_button)
        open_form.addRow("Password:", self.open_password_edit)

        open_buttons = QHBoxLayout()
        open_buttons.addWidget(self.open_button)
        open_buttons.addWidget(self.lock_button)
        open_buttons.addStretch(1)

        open_layout = QVBoxLayout(self.open_group)
        open_layout.addLayout(open_form)
        open_layout.addLayout(open_buttons)

        # -- the contents ----------------------------------------------------

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("portable-item-list")
        self.list_widget.currentItemChanged.connect(self._on_item_changed)

        self.metadata_table = QTableWidget(0, 2)
        self.metadata_table.setObjectName("portable-metadata-table")
        self.metadata_table.setHorizontalHeaderLabels(["Field", "Value"])
        self.metadata_table.verticalHeader().setVisible(False)
        self.metadata_table.setEditTriggers(QTableWidget.NoEditTriggers)

        self.thumbnail_label = QLabel("No item selected")
        self.thumbnail_label.setObjectName("portable-thumbnail")
        self.thumbnail_label.setAlignment(Qt.AlignCenter)
        self.thumbnail_label.setMinimumSize(160, 160)

        details = QWidget()
        details.setObjectName("portable-details")
        details_layout = QVBoxLayout(details)
        details_layout.addWidget(self.thumbnail_label)
        details_layout.addWidget(self.metadata_table, 1)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self.list_widget)
        splitter.addWidget(details)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        self.list_widget.setMaximumWidth(320)

        layout = QVBoxLayout(self)
        layout.addWidget(self.create_group)
        layout.addWidget(self.open_group)
        layout.addWidget(self.status)
        layout.addWidget(splitter, 1)
        self.setObjectName("portable-panel")

    # -- choosing files ----------------------------------------------------

    def choose_create_path(self) -> str | None:
        """Ask where the package should be written."""
        start = self.create_path_edit.text().strip() or str(Path.home())
        chosen, _filter = QFileDialog.getSaveFileName(
            self, "Save the portable catalogue", start, "Portable catalogue (*.pamcat)"
        )
        if not chosen:
            return None
        self.create_path_edit.setText(chosen)
        self._update_create_button()
        return chosen

    def choose_open_path(self) -> str | None:
        """Ask which package to open."""
        start = self.open_path_edit.text().strip() or str(Path.home())
        chosen, _filter = QFileDialog.getOpenFileName(
            self, "Open the portable catalogue", start, "Portable catalogue (*.pamcat)"
        )
        if not chosen:
            return None
        self.open_path_edit.setText(chosen)
        return chosen

    # -- making a package --------------------------------------------------

    def _update_password_hint(self) -> None:
        """Say how strong the password looks."""
        score = password_strength(self.password_edit.text())
        labels = [
            "Enter a password",
            "Weak password",
            "Fairly weak password",
            "Reasonable password",
            "Strong password",
        ]
        self.password_hint.setText(labels[score])

    def _update_create_button(self) -> None:
        """The Create button is live only when the form is filled in."""
        path = self.create_path_edit.text().strip()
        password = self.password_edit.text()
        confirm = self.confirm_edit.text()
        self.create_button.setEnabled(
            bool(path) and bool(password) and password == confirm
        )

    def create_package(self, media_ids: list[str] | None = None) -> Path | None:
        """Build an encrypted package of the given media.

        The password is checked twice before anything is written, and the
        package is only created when the two match — a mistyped password
        would otherwise produce a package nobody can open.
        """
        password = self.password_edit.text()
        confirm = self.confirm_edit.text()

        if not password:
            self.status.setText("A password is required.")
            return None
        if password != confirm:
            self.status.setText("The two passwords do not match.")
            return None

        target = self.create_path_edit.text().strip()
        if not target:
            self.status.setText("Choose where the package should be written.")
            return None

        if media_ids is None:
            media_ids = self.selected_media_ids()

        if not media_ids:
            self.status.setText(
                "Nothing is selected, so no package was written."
            )
            return None

        try:
            written = self.writer().build(media_ids, password, target)
        except PortableError as exc:
            self.status.setText(str(exc))
            return None
        except Exception as exc:  # noqa: BLE001 - a failure must be reported
            logger.exception("Building the portable catalogue failed")
            self.status.setText(f"The package could not be created: {exc}")
            return None

        self.status.setText(
            f"The portable catalogue was written to {written}. "
            "The original media was not included."
        )
        return written

    def writer(self):
        """The package writer, bound to the panel's archive."""
        from pam.catalogue.portable import PortableCatalogueWriter
        from pam.db.schema import Database

        database = getattr(self, "database", None)
        if database is None:
            from pam.config import AppConfig

            database = Database(AppConfig.load().database_path)
            database.connect()
            database.migrate()
            self.database = database

        return PortableCatalogueWriter(database.connect())

    def selected_media_ids(self) -> list[str]:
        """The media a package should contain.

        The panel can be given the current selection by the Catalogue
        section; on its own it falls back to the whole archive.
        """
        ids = getattr(self, "_media_ids", None)
        if ids:
            return list(ids)

        from pam.media.models import MediaRepository

        database = getattr(self, "database", None)
        if database is None:
            return []

        return [item.media_id for item in MediaRepository(database.connect()).list_all()]

    def set_media_ids(self, media_ids: list[str]) -> None:
        """Set the media a package should contain."""
        self._media_ids = list(media_ids)

    # -- opening a package -------------------------------------------------

    def open_package(self, package: Path | str | None = None) -> bool:
        """Unlock a package and show its contents."""
        target = package if package is not None else self.open_path_edit.text().strip()
        if not target:
            self.status.setText("Choose a package to open.")
            return False

        password = self.open_password_edit.text()

        try:
            catalogue = self.session.unlock(target, password)
        except PortableError as exc:
            self.status.setText(str(exc))
            self._fill_entries([])
            return False
        except Exception as exc:  # noqa: BLE001 - a failure must be reported
            logger.exception("Opening the portable catalogue failed")
            self.status.setText(f"The package could not be opened: {exc}")
            return False

        self.viewer.catalogue = catalogue
        self.viewer.package_path = Path(target)
        self._fill_entries(self.viewer.entries())

        self.lock_button.setEnabled(True)
        self.status.setText(
            f"Opened {target}: {self.viewer.summary()}. "
            "The password is not needed again for this package."
        )
        return True

    def lock_package(self) -> None:
        """Forget the unlocked package."""
        target = self.open_path_edit.text().strip()
        self.session.lock(target if target else None)
        self.viewer.close()
        self._fill_entries([])
        self.lock_button.setEnabled(False)
        self.status.setText("The catalogue is locked.")

    def is_unlocked(self) -> bool:
        """True when a package is open."""
        return self.viewer.is_open

    # -- showing the contents ----------------------------------------------

    def _fill_entries(self, entries: list[CatalogueEntry]) -> None:
        """Put the catalogue's items into the list."""
        self._entries = list(entries)
        self.list_widget.clear()
        for entry in self._entries:
            item = QListWidgetItem(entry.filename or entry.media_id)
            item.setData(Qt.UserRole, entry.media_id)
            self.list_widget.addItem(item)
        self._show_entry(None)

    def entries(self) -> list[CatalogueEntry]:
        """The items in the open catalogue."""
        return list(self._entries)

    def _on_item_changed(self, current, _previous) -> None:
        """A different item was selected."""
        if current is None:
            self._show_entry(None)
            return
        media_id = current.data(Qt.UserRole)
        self._show_entry(self.viewer.entry(media_id))

    def _show_entry(self, entry: CatalogueEntry | None) -> None:
        """Show one item's thumbnail and metadata."""
        self.metadata_table.setRowCount(0)

        if entry is None:
            self.thumbnail_label.setPixmap(QPixmap())
            self.thumbnail_label.setText("No item selected")
            return

        self._show_thumbnail(entry)

        for name, value in entry.metadata_rows():
            row = self.metadata_table.rowCount()
            self.metadata_table.insertRow(row)
            self.metadata_table.setItem(row, 0, QTableWidgetItem(name))
            self.metadata_table.setItem(row, 1, QTableWidgetItem(value))

    def _show_thumbnail(self, entry: CatalogueEntry) -> None:
        """Show an item's thumbnail."""
        if not entry.has_thumbnail:
            self.thumbnail_label.setPixmap(QPixmap())
            self.thumbnail_label.setText("No thumbnail")
            return

        pixmap = QPixmap()
        pixmap.loadFromData(entry.thumbnail, "WEBP")
        if pixmap.isNull():
            self.thumbnail_label.setPixmap(QPixmap())
            self.thumbnail_label.setText("The thumbnail could not be shown")
            return

        self.thumbnail_label.setPixmap(
            pixmap.scaled(
                160,
                160,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        )


__all__ = ["PortableCataloguePanel"]
