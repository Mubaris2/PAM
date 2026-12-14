"""The Ingestion section.

This is the screen where the user says what should go into the archive.
The rule that shapes the whole design is **review before commit**:
discovery reads the disk and changes nothing on it, the user makes a
decision per item, and only the items marked *Accept* become jobs.

The three states are deliberately distinct:

* **Pending** — not looked at yet. A pending item never becomes a job,
  so forgetting to review something is safe: it is left alone.
* **Accept** — bring it into the archive.
* **Skip** — leave it alone, permanently. A skipped file is never a
  deletion candidate and never leaves its source.

The counts per state are always on screen. "120 pending" is the number
that tells the user they have not finished, and hiding it behind a
filter would make an unfinished review look like a finished one.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from pam.db.schema import Database
from pam.ingestion.models import InclusionState, IngestionItem
from pam.ingestion.workflow import IngestionWorkflow
from pam.ui.ingestion.extractors_panel import ExtractorPanel
from pam.ui.ingestion.optical_panel import OpticalPanel
from pam.ui.ingestion.review_grid import ReviewGrid
from pam.ui.ingestion.source_selector import SourceSelector

logger = logging.getLogger(__name__)


class IngestionPanel(QWidget):
    """The Ingestion section."""

    #: Emitted with the number of jobs created when an ingestion starts.
    ingestionStarted = Signal(int)

    def __init__(
        self,
        database: Database | None = None,
        parent=None,
        workflow: IngestionWorkflow | None = None,
    ):
        super().__init__(parent)
        self.database = database or _default_database()
        self.db_connection = self.database.connect()
        self.workflow = workflow or IngestionWorkflow(self.db_connection)

        self._source = None
        self._items: list[IngestionItem] = []
        self._filter: InclusionState | None = None

        self._build()

    def _build(self) -> None:
        self.selector = SourceSelector()
        self.selector.setObjectName("source-selector")
        self.selector.sourceChosen.connect(self._on_source_chosen)

        self.state_filter = QComboBox()
        self.state_filter.setObjectName("state-filter")
        self.state_filter.addItem("All items", "")
        self.state_filter.addItem("Pending only", InclusionState.PENDING.value)
        self.state_filter.addItem("Accepted only", InclusionState.ACCEPT.value)
        self.state_filter.addItem("Skipped only", InclusionState.SKIP.value)
        self.state_filter.currentIndexChanged.connect(self._on_filter_changed)

        self.accept_button = QPushButton("Accept selected")
        self.accept_button.setObjectName("accept-selected")
        self.accept_button.clicked.connect(self._on_accept_selected)

        self.skip_button = QPushButton("Skip selected")
        self.skip_button.setObjectName("skip-selected")
        self.skip_button.clicked.connect(self._on_skip_selected)

        self.accept_all_button = QPushButton("Accept all")
        self.accept_all_button.setObjectName("accept-all")
        self.accept_all_button.clicked.connect(self._on_accept_all)

        self.skip_all_button = QPushButton("Skip all")
        self.skip_all_button.setObjectName("skip-all")
        self.skip_all_button.clicked.connect(self._on_skip_all)

        self.start_button = QPushButton("Start ingestion")
        self.start_button.setObjectName("start-ingestion")
        self.start_button.clicked.connect(self.start_ingestion)
        self.start_button.setEnabled(False)

        self.counts_label = QLabel("")
        self.counts_label.setObjectName("state-counts")

        self.grid = ReviewGrid()
        self.grid.setObjectName("review-grid")
        self.grid.stateChanged.connect(self._on_state_changed)

        self.status = QLabel("Choose a folder or a removable device to begin.")
        self.status.setObjectName("ingestion-status")
        self.status.setWordWrap(True)

        toolbar = QHBoxLayout()
        toolbar.addWidget(QLabel("Show:"))
        toolbar.addWidget(self.state_filter)
        toolbar.addWidget(self.accept_button)
        toolbar.addWidget(self.skip_button)
        toolbar.addWidget(self.accept_all_button)
        toolbar.addWidget(self.skip_all_button)
        toolbar.addStretch(1)
        toolbar.addWidget(self.start_button)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.addWidget(self.selector)
        left_layout.addWidget(self.status)
        left_layout.addWidget(self.counts_label)
        left_layout.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidget(self.grid)
        scroll.setWidgetResizable(True)
        scroll.setObjectName("review-scroll")

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        left.setMinimumWidth(300)
        left.setMaximumWidth(420)

        # An optical disc is a different kind of source, so it gets its
        # own tab rather than being squeezed into the folder workflow.
        self.optical_panel = OpticalPanel()
        self.optical_panel.setObjectName("optical-panel")
        self.optical_panel.extractionFinished.connect(self._on_optical_finished)

        self.extractors_panel = ExtractorPanel(database=self.database)
        self.extractors_panel.setObjectName("extractors-panel")

        self.tabs = QTabWidget()
        self.tabs.setObjectName("ingestion-tabs")
        self.tabs.addTab(splitter, "Folder or device")
        self.tabs.addTab(self.optical_panel, "Optical disc")
        self.tabs.addTab(self.extractors_panel, "Extractors")

        layout = QVBoxLayout(self)
        layout.addLayout(toolbar)
        layout.addWidget(self.tabs, 1)
        self.setObjectName("ingestion-panel")

    # -- sources ---------------------------------------------------------

    def _on_source_chosen(self, path: str) -> None:
        """The user chose a source: discover what is in it."""
        self.status.setText(f"Looking at {path}…")
        # No source type is forced: the workflow looks at the path, so a
        # removable device is identified by its filesystem UUID rather
        # than by its mount point, which changes between reboots.
        self.source = self.workflow.add_source(path)
        self.items = self.workflow.discover(self.source)
        self._filter = None
        self.state_filter.setCurrentIndex(0)
        self._refresh_grid()
        self.status.setText(
            f"Found {len(self.items)} item(s) in {Path(path).name or path}."
        )

    def set_source_and_items(
        self, source, items: list[IngestionItem]
    ) -> None:
        """Show a source and its items, bypassing discovery.

        This is what the tests use, and what a future "resume a review"
        feature would use.
        """
        self._source = source
        self._items = list(items)
        self._refresh_grid()
        self.status.setText(f"{len(self._items)} item(s) to review.")

    @property
    def source(self):
        """The source currently under review."""
        return self._source

    @source.setter
    def source(self, value) -> None:
        self._source = value

    @property
    def items(self) -> list[IngestionItem]:
        """The items currently under review."""
        return list(self._items)

    @items.setter
    def items(self, value: list[IngestionItem]) -> None:
        self._items = list(value)

    def _on_optical_finished(self, report) -> None:
        """An optical disc was read: bring its files into the review.

        The recovered files become review items like any other source.
        The user still decides what goes in; the disc being rescued
        does not mean every file on it is wanted.
        """
        from pam.ingestion.optical import discovered_from

        files = report.files
        if not files:
            self.status.setText(
                f"The disc yielded no usable files. {report.describe()}"
            )
            return

        source = self.workflow.add_source(str(Path(files[0]).parent))
        self.source = source
        self.items = self.workflow.discover(source)
        self._filter = None
        self.state_filter.setCurrentIndex(0)
        self._refresh_grid()
        self.status.setText(
            f"{len(self.items)} file(s) from the disc are ready to review. "
            f"{report.describe()}"
        )

    # -- the grid --------------------------------------------------------

    def _refresh_grid(self) -> None:
        """Rebuild the grid from the current items and filter."""
        visible = self._visible_items()
        self.grid.set_items(visible)
        self._update_counts()
        self.start_button.setEnabled(
            self._source is not None and bool(self.accepted_items())
        )

    def _visible_items(self) -> list[IngestionItem]:
        if self._filter is None:
            return list(self._items)
        return [i for i in self._items if i.inclusion_state is self._filter]

    def _on_filter_changed(self, _index: int) -> None:
        """The user chose which states to look at."""
        value = self.state_filter.currentData()
        self._filter = InclusionState(value) if value else None
        self._refresh_grid()

    def accepted_items(self) -> list[IngestionItem]:
        """The items marked for ingestion."""
        return [i for i in self._items if i.inclusion_state is InclusionState.ACCEPT]

    def skipped_items(self) -> list[IngestionItem]:
        """The items the user has said to leave alone."""
        return [i for i in self._items if i.inclusion_state is InclusionState.SKIP]

    def pending_items(self) -> list[IngestionItem]:
        """The items nobody has decided about yet."""
        return [i for i in self._items if i.inclusion_state is InclusionState.PENDING]

    def _update_counts(self) -> None:
        """Say how many items are in each state."""
        self.counts_label.setText(
            f"{len(self.accepted_items())} accepted · "
            f"{len(self.skipped_items())} skipped · "
            f"{len(self.pending_items())} pending"
        )

    # -- decisions -------------------------------------------------------

    def _on_state_changed(self, file_path: str, state_value: str) -> None:
        """A row's state was changed: record it."""
        item = self._find(file_path)
        if item is None:
            return
        state = InclusionState(state_value)
        self.workflow.set_state(item, state)
        self._update_counts()
        self.start_button.setEnabled(bool(self.accepted_items()))

    def _find(self, file_path: str) -> IngestionItem | None:
        for item in self._items:
            if item.file_path == file_path:
                return item
        return None

    def _on_accept_selected(self) -> None:
        """Accept the selected rows."""
        chosen = self.grid.selected_items()
        if not chosen:
            return
        for item in chosen:
            self.workflow.set_state(item, InclusionState.ACCEPT)
        self._refresh_grid()

    def _on_skip_selected(self) -> None:
        """Skip the selected rows."""
        chosen = self.grid.selected_items()
        if not chosen:
            return
        for item in chosen:
            self.workflow.set_state(item, InclusionState.SKIP)
        self._refresh_grid()

    def _on_accept_all(self) -> None:
        """Accept every item under review."""
        if self._source is None:
            return
        self.workflow.accept_all(self._source.source_id)
        for item in self._items:
            item.inclusion_state = InclusionState.ACCEPT
        self._refresh_grid()

    def _on_skip_all(self) -> None:
        """Skip every item under review."""
        if self._source is None:
            return
        self.workflow.skip_all(self._source.source_id)
        for item in self._items:
            item.inclusion_state = InclusionState.SKIP
        self._refresh_grid()

    # -- starting --------------------------------------------------------

    def start_ingestion(self) -> int:
        """Create ingestion jobs for the accepted items.

        Only accepted items become jobs. A skipped or pending item is
        never acted on, so an unfinished review cannot cause an
        unwanted import.
        """
        if self._source is None:
            return 0

        accepted = self.accepted_items()
        if not accepted:
            self.status.setText("Nothing is marked Accept yet.")
            return 0

        job_ids = self.workflow.commit(self._source.source_id)
        self.status.setText(
            f"Started ingestion of {len(job_ids)} item(s)."
        )
        self.ingestionStarted.emit(len(job_ids))
        return len(job_ids)


def _default_database() -> Database:
    from pam.config import AppConfig

    database = Database(AppConfig.load().database_path)
    database.connect()
    database.migrate()
    return database
