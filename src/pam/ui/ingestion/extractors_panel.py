"""The extractor management panel.

This panel answers three questions the user has about the external
tools PAM uses:

* **Which ones are there?** ExifTool for images, FFprobe for videos.
* **Are they switched on?** An extractor that is off is not run during
  ingestion or re-extraction.
* **What do I do about a missing one?** The panel names the package and
  shows the command to install it.

The last one is the part with a rule attached: **PAM never installs
anything by itself.** The panel shows the command and lets the user run
it. An application that quietly shells out to a package manager is an
application that surprises people, and a user with a managed workstation
has no way to let it do that at all.

The panel also offers a re-extraction: pick some media already in the
archive and run the currently enabled extractors over it again. That is
the way to pick up metadata from a tool that was installed after the
photographs were imported.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.media.models import LogicalMedia
from pam.metadata.installation import (
    ExtractorSettings,
    ExtractorSettingsStore,
    ReExtractionResult,
    ReExtractor,
    ToolInspector,
    ToolStatus,
)
from pam.metadata.registry import ExtractorRegistry

logger = logging.getLogger(__name__)


class _ExtractorRow(QWidget):
    """One extractor: its name, its switch, and its availability."""

    toggled = Signal(str, bool)

    def __init__(self, name: str, status: ToolStatus, enabled: bool, parent=None):
        super().__init__(parent)
        self.name = name
        self.status = status

        self.enabled_box = QCheckBox("Enabled")
        self.enabled_box.setObjectName(f"extractor-{name}-enabled")
        self.enabled_box.setChecked(enabled)
        self.enabled_box.toggled.connect(
            lambda checked: self.toggled.emit(self.name, checked)
        )

        self.availability = QLabel("")
        self.availability.setObjectName(f"extractor-{name}-availability")

        self.hint = QLabel("")
        self.hint.setObjectName(f"extractor-{name}-hint")
        self.hint.setWordWrap(True)
        self.hint.setTextInteractionFlags(
            self.hint.textInteractionFlags() | Qt.TextSelectableByMouse
        )

        text = QLabel(status.detail or "")
        text.setObjectName(f"extractor-{name}-description")

        top = QHBoxLayout()
        top.addWidget(self.enabled_box)
        top.addWidget(text, 1)
        top.addWidget(self.availability)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(top)
        layout.addWidget(self.hint)
        self.setObjectName(f"extractor-row-{name}")

    def set_status(self, status: ToolStatus) -> None:
        """Show a new availability status."""
        self.status = status
        self.availability.setText("installed" if status.available else "not installed")
        self.hint.setText(status.install_hint)
        self.hint.setVisible(bool(status.install_hint))


class ExtractorPanel(QWidget):
    """The extractor management panel."""

    #: Emitted with the extractors that were switched on or off.
    enabledChanged = Signal(str, bool)

    #: Emitted with the results of a re-extraction.
    reExtractionFinished = Signal(list)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        registry: ExtractorRegistry | None = None,
        settings_store: ExtractorSettingsStore | None = None,
        inspector: ToolInspector | None = None,
        re_extractor: ReExtractor | None = None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()

        self.registry = registry or ExtractorRegistry()
        self.settings_store = settings_store or ExtractorSettingsStore()
        self.inspector = inspector or ToolInspector()
        self.re_extractor = re_extractor or ReExtractor(
            self.db_connection, registry=self.registry
        )

        self._rows: dict[str, _ExtractorRow] = {}
        self._media: list[LogicalMedia] = []

        self._build()
        self.refresh()

    def _build(self) -> None:
        self.extractors_group = QGroupBox("Extractors")
        self.extractors_layout = QVBoxLayout(self.extractors_group)

        self.media_list = QListWidget()
        self.media_list.setObjectName("reextract-media")
        self.media_list.setSelectionMode(QListWidget.ExtendedSelection)

        self.reextract_button = QPushButton("Re-extract selected")
        self.reextract_button.setObjectName("reextract")
        self.reextract_button.clicked.connect(self.reextract_selected)

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setObjectName("refresh-extractors")
        self.refresh_button.clicked.connect(self.refresh)

        self.status = QLabel("")
        self.status.setObjectName("extractor-status")
        self.status.setWordWrap(True)

        media_group = QGroupBox("Media to re-extract")
        media_layout = QVBoxLayout(media_group)
        media_layout.addWidget(self.media_list)
        media_layout.addWidget(self.reextract_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.extractors_group)
        layout.addWidget(media_group, 1)
        layout.addWidget(self.status)
        layout.addWidget(self.refresh_button)
        self.setObjectName("extractors-panel")

    # -- the extractors --------------------------------------------------

    def refresh(self) -> list[ToolStatus]:
        """Rebuild the list of extractors and their statuses."""
        self.settings_store.apply_to(self.registry)
        settings = self.settings_store.load()

        # Remove the rows for extractors that are no longer registered.
        for name in list(self._rows):
            if name not in self.registry.names:
                widget = self._rows.pop(name)
                self.extractors_layout.removeWidget(widget)
                widget.deleteLater()

        statuses: list[ToolStatus] = []
        for name in self.registry.names:
            status = self._status_for(name)
            statuses.append(status)

            row = self._rows.get(name)
            if row is None:
                row = _ExtractorRow(
                    name, status, settings.is_enabled(name), parent=self
                )
                row.toggled.connect(self._on_toggled)
                self._rows[name] = row
                self.extractors_layout.addWidget(row)
            row.set_status(status)
            row.enabled_box.blockSignals(True)
            row.enabled_box.setChecked(settings.is_enabled(name))
            row.enabled_box.blockSignals(False)

        self._refresh_media()
        return statuses

    def _status_for(self, name: str) -> ToolStatus:
        """The status of one extractor.

        The availability comes from the extractor itself, which knows how
        it checks for its tool; the inspector supplies the package name
        and the install hint.
        """
        base = self.inspector.status(name)
        info = self.registry.info(name)
        if info is None:
            return base
        return ToolStatus(
            name=name,
            executable=info.executable or base.executable,
            available=info.available,
            package=base.package,
            distribution=base.distribution,
            detail=info.detail or base.detail,
        )

    def _on_toggled(self, name: str, enabled: bool) -> None:
        """The user switched an extractor on or off."""
        self.settings_store.set_enabled(name, enabled)
        self.registry.set_enabled(name, enabled)
        self.enabledChanged.emit(name, enabled)
        self.status.setText(
            f"{name} is now {'enabled' if enabled else 'disabled'}."
        )

    def is_enabled(self, name: str) -> bool:
        """Whether an extractor is currently switched on."""
        return self.registry.is_enabled(name)

    def statuses(self) -> list[ToolStatus]:
        """The status of every extractor."""
        return [self._status_for(name) for name in self.registry.names]

    def hint_for(self, name: str) -> str:
        """The install hint for one extractor."""
        return self.inspector.hint_for(name)

    # -- the media -------------------------------------------------------

    def _refresh_media(self) -> None:
        """Reload the media the user can re-extract."""
        from pam.media.repository import MediaService

        self._media = MediaService(self.db_connection).list_all()
        self.media_list.clear()
        for item in self._media:
            self.media_list.addItem(QListWidgetItem(item.display_name()))
        self.reextract_button.setEnabled(bool(self._media))

    def set_media(self, items: list[LogicalMedia]) -> None:
        """Show a given set of media, bypassing the database."""
        self._media = list(items)
        self.media_list.clear()
        for item in self._media:
            self.media_list.addItem(QListWidgetItem(item.display_name()))
        self.reextract_button.setEnabled(bool(self._media))

    def selected_media_ids(self) -> list[str]:
        """The media the user picked."""
        chosen: list[str] = []
        for row in self.media_list.selectedItems():
            index = self.media_list.row(row)
            if 0 <= index < len(self._media):
                chosen.append(self._media[index].media_id)
        return chosen

    # -- re-extracting ---------------------------------------------------

    def reextract_selected(self) -> list[ReExtractionResult]:
        """Run the enabled extractors over the selected media."""
        media_ids = self.selected_media_ids()
        if not media_ids:
            self.status.setText("Select some media to re-extract first.")
            return []

        results = self.re_extractor.re_extract_many(media_ids)

        written = sum(r.fields_written for r in results)
        failed = [r for r in results if r.failed]
        if failed:
            self.status.setText(
                f"{written} field(s) written; {len(failed)} item(s) could not "
                "be re-extracted. " + failed[0].detail
            )
        else:
            self.status.setText(
                f"Re-extracted {len(results)} item(s); {written} field(s) written."
            )

        self.reExtractionFinished.emit(results)
        return results


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database
