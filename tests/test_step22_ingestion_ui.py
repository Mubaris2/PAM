"""Step 22: the Ingestion UI with per-item inclusion states."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.ingestion.models import (  # noqa: E402
    InclusionState,
    IngestionItem,
    IngestionSource,
    SourceType,
)
from pam.ingestion.workflow import IngestionWorkflow  # noqa: E402
from pam.ui.ingestion.panel import IngestionPanel  # noqa: E402
from pam.ui.ingestion.review_grid import ReviewGrid  # noqa: E402
from pam.ui.ingestion.source_selector import SourceSelector  # noqa: E402


@pytest.fixture(scope="session")
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture
def workflow(db) -> IngestionWorkflow:
    return IngestionWorkflow(db.connect())


def make_files(root: Path, names: list[str]) -> None:
    """Create small files with distinct content."""
    for index, name in enumerate(names):
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(f"content for {name} {index}".encode())


def make_item(path: str, state: InclusionState = InclusionState.PENDING) -> IngestionItem:
    return IngestionItem(
        source_id="s1",
        file_path=path,
        inclusion_state=state,
        size_bytes=1234,
    )


# --------------------------------------------------------------------------
# The source selector
# --------------------------------------------------------------------------


class TestSourceSelector:
    def test_the_selector_starts_with_no_path(self, app) -> None:
        selector = SourceSelector()

        assert selector.current_path() == ""

    def test_a_typed_path_is_the_current_path(self, app) -> None:
        selector = SourceSelector()

        selector.path_edit.setText("/tmp/photos")

        assert selector.current_path() == "/tmp/photos"

    def test_a_path_that_does_not_exist_cannot_be_used(self, app) -> None:
        selector = SourceSelector()

        selector.path_edit.setText("/no/such/place")

        assert not selector.use_button.isEnabled()

    def test_a_path_that_exists_can_be_used(self, app, tmp_path) -> None:
        selector = SourceSelector()

        selector.path_edit.setText(str(tmp_path))

        assert selector.use_button.isEnabled()

    def test_choosing_a_source_emits_its_path(self, app, tmp_path) -> None:
        selector = SourceSelector()
        seen: list[str] = []
        selector.sourceChosen.connect(seen.append)

        selector.path_edit.setText(str(tmp_path))
        selector.use_button.click()

        assert seen == [str(tmp_path)]

    def test_no_path_emits_nothing(self, app) -> None:
        selector = SourceSelector()
        seen: list[str] = []
        selector.sourceChosen.connect(seen.append)

        selector.use_button.click()

        assert seen == []


# --------------------------------------------------------------------------
# The review grid
# --------------------------------------------------------------------------


class TestReviewGrid:
    def test_the_grid_starts_empty(self, app) -> None:
        grid = ReviewGrid()

        assert grid.item_count() == 0

    def test_the_grid_shows_the_items(self, app) -> None:
        grid = ReviewGrid()

        grid.set_items([make_item("/tmp/a.jpg"), make_item("/tmp/b.jpg")])

        assert grid.item_count() == 2

    def test_the_grid_shows_the_filename(self, app) -> None:
        grid = ReviewGrid()

        grid.set_items([make_item("/tmp/a.jpg")])

        assert "a.jpg" in grid.table.item(0, 0).text()

    def test_a_row_starts_pending(self, app) -> None:
        grid = ReviewGrid()

        grid.set_items([make_item("/tmp/a.jpg")])

        assert grid.state_of("/tmp/a.jpg") is InclusionState.PENDING

    def test_the_combo_offers_all_three_states(self, app) -> None:
        grid = ReviewGrid()

        grid.set_items([make_item("/tmp/a.jpg")])

        combo = grid.table.cellWidget(0, 2)
        values = [combo.itemData(i) for i in range(combo.count())]

        assert values == ["accept", "skip", "pending"]

    def test_the_combo_shows_the_current_state(self, app) -> None:
        grid = ReviewGrid()

        grid.set_items([make_item("/tmp/a.jpg", InclusionState.SKIP)])

        combo = grid.table.cellWidget(0, 2)

        assert combo.currentData() == "skip"

    def test_changing_the_combo_changes_the_state(self, app) -> None:
        grid = ReviewGrid()
        grid.set_items([make_item("/tmp/a.jpg")])

        combo = grid.table.cellWidget(0, 2)
        combo.setCurrentIndex(combo.findData("accept"))

        assert grid.state_of("/tmp/a.jpg") is InclusionState.ACCEPT

    def test_changing_the_combo_reports_the_change(self, app) -> None:
        grid = ReviewGrid()
        grid.set_items([make_item("/tmp/a.jpg")])
        seen: list[tuple[str, str]] = []
        grid.stateChanged.connect(lambda path, value: seen.append((path, value)))

        combo = grid.table.cellWidget(0, 2)
        combo.setCurrentIndex(combo.findData("skip"))

        assert seen == [("/tmp/a.jpg", "skip")]

    def test_the_selected_items_are_reported(self, app) -> None:
        grid = ReviewGrid()
        grid.set_items([make_item("/tmp/a.jpg"), make_item("/tmp/b.jpg")])

        grid.table.selectRow(0)

        assert [i.file_path for i in grid.selected_items()] == ["/tmp/a.jpg"]


# --------------------------------------------------------------------------
# The panel
# --------------------------------------------------------------------------


class TestIngestionPanel:
    def test_the_panel_starts_with_nothing(self, app, db) -> None:
        panel = IngestionPanel(database=db)

        assert panel.grid.item_count() == 0
        assert not panel.start_button.isEnabled()

    def test_choosing_a_directory_discovers_its_files(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.mp4"])
        panel = IngestionPanel(database=db)

        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        assert panel.grid.item_count() == 2

    def test_the_discovered_items_start_pending(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg"])
        panel = IngestionPanel(database=db)

        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        assert panel.pending_items()
        assert not panel.accepted_items()

    def test_the_counts_are_shown(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)

        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        assert "2 pending" in panel.counts_label.text()

    def test_an_item_can_be_accepted(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        combo = panel.grid.table.cellWidget(0, 2)
        combo.setCurrentIndex(combo.findData("accept"))

        assert len(panel.accepted_items()) == 1

    def test_an_item_can_be_skipped(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        combo = panel.grid.table.cellWidget(0, 2)
        combo.setCurrentIndex(combo.findData("skip"))

        assert len(panel.skipped_items()) == 1

    def test_a_decision_is_recorded_in_the_database(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        combo = panel.grid.table.cellWidget(0, 2)
        combo.setCurrentIndex(combo.findData("accept"))

        stored = db.connect().execute(
            "SELECT inclusion_state FROM ingestion_items"
        ).fetchone()

        assert stored["inclusion_state"] == "accept"

    def test_accepting_the_selection_accepts_those_rows(
        self, app, db, tmp_path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        panel.grid.table.selectRow(0)
        panel.accept_button.click()

        assert len(panel.accepted_items()) == 1
        assert len(panel.pending_items()) == 1

    def test_skipping_the_selection_skips_those_rows(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        panel.grid.table.selectRow(0)
        panel.skip_button.click()

        assert len(panel.skipped_items()) == 1

    def test_accept_all_accepts_everything(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg", "c.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        panel.accept_all_button.click()

        assert len(panel.accepted_items()) == 3
        assert not panel.pending_items()

    def test_skip_all_skips_everything(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        panel.skip_all_button.click()

        assert len(panel.skipped_items()) == 2

    def test_the_filter_shows_only_the_skipped_items(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()
        panel.skip_all_button.click()

        index = panel.state_filter.findData("skip")
        panel.state_filter.setCurrentIndex(index)

        assert panel.grid.item_count() == 2
        assert all(i.is_skipped for i in panel.grid.items())

    def test_the_filter_shows_only_the_pending_items(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        index = panel.state_filter.findData("pending")
        panel.state_filter.setCurrentIndex(index)

        assert panel.grid.item_count() == 2

    def test_the_filter_can_show_everything_again(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        panel.state_filter.setCurrentIndex(panel.state_filter.findData("skip"))
        panel.state_filter.setCurrentIndex(0)

        assert panel.grid.item_count() == 2

    def test_a_skipped_item_can_be_reconsidered(self, app, db, tmp_path) -> None:
        """The exercise from Learning.md: re-include a skipped item."""
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()
        panel.skip_all_button.click()

        panel.state_filter.setCurrentIndex(panel.state_filter.findData("skip"))
        combo = panel.grid.table.cellWidget(0, 2)
        combo.setCurrentIndex(combo.findData("accept"))

        assert len(panel.accepted_items()) == 1
        assert len(panel.skipped_items()) == 1

    def test_starting_ingestion_creates_jobs_for_accepted_items_only(
        self, app, db, tmp_path
    ) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        panel.grid.table.selectRow(0)
        panel.accept_button.click()

        created = panel.start_ingestion()

        assert created == 1

        rows = db.connect().execute(
            "SELECT job_type, job_config FROM jobs WHERE job_type = 'ingest_item'"
        ).fetchall()
        assert len(rows) == 1
        assert "a.jpg" in rows[0]["job_config"]

    def test_a_skipped_item_never_becomes_a_job(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()
        panel.skip_all_button.click()

        created = panel.start_ingestion()

        assert created == 0
        rows = db.connect().execute(
            "SELECT * FROM jobs WHERE job_type = 'ingest_item'"
        ).fetchall()
        assert rows == []

    def test_a_pending_item_never_becomes_a_job(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        created = panel.start_ingestion()

        assert created == 0

    def test_a_skipped_file_stays_at_its_source(self, app, db, tmp_path) -> None:
        """A skip is a decision, not a move."""
        make_files(tmp_path, ["a.jpg", "b.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()
        panel.skip_all_button.click()
        panel.start_ingestion()

        assert (tmp_path / "a.jpg").exists()
        assert (tmp_path / "b.jpg").exists()

    def test_starting_ingestion_reports_the_job_count(self, app, db, tmp_path) -> None:
        make_files(tmp_path, ["a.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()
        panel.accept_all_button.click()

        seen: list[int] = []
        panel.ingestionStarted.connect(seen.append)
        panel.start_ingestion()

        assert seen == [1]

    def test_the_start_button_is_only_enabled_with_accepted_items(
        self, app, db, tmp_path
    ) -> None:
        make_files(tmp_path, ["a.jpg"])
        panel = IngestionPanel(database=db)
        panel.selector.path_edit.setText(str(tmp_path))
        panel.selector.use_button.click()

        assert not panel.start_button.isEnabled()

        panel.accept_all_button.click()

        assert panel.start_button.isEnabled()


# --------------------------------------------------------------------------
# The section in the window
# --------------------------------------------------------------------------


class TestIngestionSection:
    def test_the_ingestion_section_is_enabled(self, app, tmp_path, monkeypatch) -> None:
        from pam.ui.main_window import READY_SECTIONS, SECTIONS

        assert "Ingestion" in SECTIONS
        assert "Ingestion" in READY_SECTIONS

    def test_the_window_opens_the_ingestion_section(
        self, app, tmp_path, monkeypatch
    ) -> None:
        from pam.ui.main_window import MainWindow

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
        window = MainWindow()

        window.select_section("Ingestion")

        assert window.nav.currentRow() == 2
        window.deleteLater()
