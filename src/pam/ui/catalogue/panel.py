"""The Catalogue section.

The Catalogue section is where the user turns a *part* of the archive
into a standalone representation: the metadata of the selected media,
and a 128 pixel WebP thumbnail of each one.

The screen is built around three ideas.

**The filter comes first.** The Catalogue section shows the same
filter interface as the Archive section — the built-in classification
and the quick search — so the user can say what the catalogue should
contain before anything is written. The count of what is currently
selected is always on screen, because the catalogue is exactly those
items.

**The original media is never included.** A catalogue is a
*representation*: metadata and small thumbnails. The full-resolution
media stays in the archive, where the two-copy rule protects it.

**The work is tracked as a job.** Catalogue generation is Normal
priority work, and the panel shows the job and its progress, because a
catalogue of a large archive takes a while and silence would look like
a hang.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pam.catalogue.generator import (
    CatalogueGenerator,
    CatalogueReport,
    CatalogueStatus,
)
from pam.db.schema import Database
from pam.jobs.models import JobState
from pam.ui.catalogue.filter_view import CatalogueFilterView

logger = logging.getLogger(__name__)


class CataloguePanel(QWidget):
    """The Catalogue section."""

    #: Emitted with the path of a catalogue that was written.
    catalogueGenerated = Signal(str)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        generator: CatalogueGenerator | None = None,
        filter_view: CatalogueFilterView | None = None,
        portable_panel=None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()
        self.generator = generator or CatalogueGenerator(self.db_connection)

        self._report: CatalogueReport | None = None

        self._build(filter_view, portable_panel)

    # -- building ----------------------------------------------------------

    def _build(self, filter_view: CatalogueFilterView | None, portable_panel) -> None:
        from pam.ui.catalogue.portable_panel import PortableCataloguePanel

        self.filter_view = filter_view or CatalogueFilterView(
            database=self.database
        )
        self.filter_view.setObjectName("catalogue-filter-view")
        self.filter_view.filterChanged.connect(self._on_filter_changed)

        #: The portable catalogue panel, which lives on its own tab
        #: beside the plain catalogue. It shares this panel's filter,
        #: so the package holds exactly the items the user selected.
        self.portable_panel = portable_panel or PortableCataloguePanel()
        self.portable_panel.setObjectName("portable-panel")
        self.portable_panel.database = self.database

        self.output_edit = QLineEdit()
        self.output_edit.setObjectName("catalogue-output-path")
        self.output_edit.setPlaceholderText("Where should the catalogue be written?")
        self.output_edit.setText(str(_default_output_dir()))

        self.browse_button = QPushButton("Browse…")
        self.browse_button.setObjectName("catalogue-browse")
        self.browse_button.clicked.connect(self.choose_output_dir)

        self.generate_button = QPushButton("Generate Catalogue")
        self.generate_button.setObjectName("catalogue-generate")
        self.generate_button.setToolTip(
            "Write the metadata and 128px WebP thumbnails of the "
            "selected items into a catalogue."
        )
        self.generate_button.clicked.connect(self.generate)

        self.summary = QLabel(
            "Choose a filter and press Generate Catalogue."
        )
        self.summary.setObjectName("catalogue-summary")
        self.summary.setWordWrap(True)

        self.job_label = QLabel("No catalogue has been generated yet.")
        self.job_label.setObjectName("catalogue-job-status")
        self.job_label.setWordWrap(True)

        self.results_table = QTableWidget(0, 4)
        self.results_table.setObjectName("catalogue-results-table")
        self.results_table.setHorizontalHeaderLabels(
            ["Item", "Result", "Detail", "Thumbnail"]
        )
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.setEditTriggers(QTableWidget.NoEditTriggers)

        output_row = QHBoxLayout()
        output_row.addWidget(QLabel("Output:"))
        output_row.addWidget(self.output_edit, 1)
        output_row.addWidget(self.browse_button)

        buttons = QHBoxLayout()
        buttons.addWidget(self.generate_button)
        buttons.addStretch(1)

        catalogue_page = QWidget()
        catalogue_page.setObjectName("catalogue-page")
        catalogue_layout = QVBoxLayout(catalogue_page)
        catalogue_layout.addWidget(self.filter_view)
        catalogue_layout.addLayout(output_row)
        catalogue_layout.addLayout(buttons)
        catalogue_layout.addWidget(self.summary)
        catalogue_layout.addWidget(self.job_label)
        catalogue_layout.addWidget(self.results_table, 1)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("catalogue-tabs")
        self.tabs.addTab(catalogue_page, "Catalogue")
        self.tabs.addTab(self.portable_panel, "Portable")

        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs, 1)
        self.setObjectName("catalogue-panel")

    # -- entering the section ---------------------------------------------

    def on_enter(self) -> None:
        """Refresh when the user arrives.

        The archive may have changed since the section was last used,
        and the filter's job is to describe what is there now.
        """
        self.filter_view.refresh()

    # -- filtering ---------------------------------------------------------

    def _on_filter_changed(self, _media_ids: list[str]) -> None:
        """The filter changed: say how many items are selected."""
        count = len(self.filter_view.media_ids())
        noun = "item" if count == 1 else "items"
        # The portable tab uses the same selection, so a package holds
        # exactly the items the user has chosen here.
        self.portable_panel.set_media_ids(self.filter_view.media_ids())
        self.summary.setText(
            f"{count} {noun} selected. A catalogue holds their metadata "
            "and 128px WebP thumbnails — never the original media."
        )

    def selected_media_ids(self) -> list[str]:
        """The ids the catalogue would contain."""
        return self.filter_view.media_ids()

    # -- choosing where to write -------------------------------------------

    def choose_output_dir(self) -> str | None:
        """Ask the user where the catalogue should go.

        The dialog is a method so a test can replace it instead of
        opening a window.
        """
        start = self.output_edit.text().strip() or str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose a folder", start)
        if not chosen:
            return None
        self.output_edit.setText(chosen)
        return chosen

    def output_dir(self) -> str:
        """Where the catalogue would be written."""
        return self.output_edit.text().strip()

    # -- generating --------------------------------------------------------

    def generate(self) -> CatalogueReport | None:
        """Write the catalogue.

        The work is recorded as a Normal priority job, and the result is
        reported one item at a time — an item whose thumbnail could not
        be made is shown as such rather than being quietly dropped.
        """
        media_ids = self.selected_media_ids()
        if not media_ids:
            self.summary.setText(
                "Nothing is selected, so no catalogue was written."
            )
            return None

        target = self.output_dir()
        if not target:
            self.summary.setText(
                "Choose where the catalogue should be written first."
            )
            return None

        root = Path(target)
        # The catalogue lives in its own folder inside the chosen
        # directory, so several catalogues can sit side by side and
        # none of them overwrites another.
        destination = root / "catalogue"

        try:
            report = self.generator.generate(media_ids, destination)
        except Exception as exc:  # noqa: BLE001 - a failure must be reported
            logger.exception("Generating the catalogue failed")
            self.summary.setText(f"The catalogue could not be generated: {exc}")
            return None

        self._report = report
        self._show_report(report)
        self.catalogueGenerated.emit(str(report.root))
        return report

    def _show_report(self, report: CatalogueReport) -> None:
        """Show what happened, one item at a time."""
        self.results_table.setRowCount(0)

        for result in report.results:
            row = self.results_table.rowCount()
            self.results_table.insertRow(row)

            name = QTableWidgetItem(result.filename or result.media_id)
            name.setToolTip(result.media_id)
            self.results_table.setItem(row, 0, name)

            self.results_table.setItem(
                row, 1, QTableWidgetItem(_status_label(result.status))
            )

            detail = QTableWidgetItem(result.detail or "")
            detail.setToolTip(result.detail or "")
            self.results_table.setItem(row, 2, detail)

            self.results_table.setItem(
                row, 3, QTableWidgetItem(result.thumbnail or "")
            )

        self.summary.setText(report.summary())

        if report.job_id:
            job = self.generator.scheduler.get(report.job_id)
            if job is not None:
                self.job_label.setText(
                    f"Job {job.job_id}: {job.state.value} "
                    f"({job.progress.current}/{job.progress.total}), "
                    f"{job.priority.value} priority"
                )
                return

        self.job_label.setText(f"Catalogue written to {report.root}")

    def report(self) -> CatalogueReport | None:
        """The last catalogue that was generated."""
        return self._report

    def results(self) -> list[tuple[str, str]]:
        """The results of the last generation, as plain data."""
        rows: list[tuple[str, str]] = []
        for row in range(self.results_table.rowCount()):
            name = self.results_table.item(row, 0)
            result = self.results_table.item(row, 1)
            if name is None or result is None:
                continue
            rows.append((name.text(), result.text()))
        return rows


def _status_label(status: CatalogueStatus) -> str:
    """How each outcome is worded for the user."""
    return {
        CatalogueStatus.INCLUDED: "included",
        CatalogueStatus.THUMBNAIL_MISSING: "included, no thumbnail",
        CatalogueStatus.FAILED: "failed",
    }[status]


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database


def _default_output_dir() -> Path:
    from pam.config import AppConfig

    return AppConfig.load().data_dir


__all__ = ["CataloguePanel"]
