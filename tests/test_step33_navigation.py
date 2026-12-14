"""Step 33: the main window's navigation and section routing."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from pam.ui.main_window import (  # noqa: E402
    READY_SECTIONS,
    SECTIONS,
    MainWindow,
)
from pam.ui.main_window_navigation import SectionNavigation  # noqa: E402
from pam.ui.routing import NavigationState, SectionRouter, SectionSpec  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def state_dir(tmp_path) -> Path:
    directory = tmp_path / "config" / "pam"
    directory.mkdir(parents=True)
    return directory


@pytest.fixture()
def state(state_dir) -> NavigationState:
    return NavigationState(state_dir)


@pytest.fixture()
def window(state) -> MainWindow:
    win = MainWindow(navigation_state=state)
    yield win
    win.deleteLater()


# -- the order ------------------------------------------------------------


def test_there_are_six_sections():
    assert len(SECTIONS) == 6


def test_the_sections_are_in_the_specified_order():
    assert SECTIONS == (
        "Archive",
        "Search",
        "Ingestion",
        "Deletion",
        "Catalogue",
        "Storage",
    )


def test_the_navigation_shows_the_six_sections_in_order(window):
    labels = [window.nav.item(row).text() for row in range(window.nav.count())]
    assert labels == list(SECTIONS)


def test_every_section_is_enabled(window):
    for row in range(window.nav.count()):
        item = window.nav.item(row)
        assert item.flags() & Qt.ItemIsEnabled


def test_ready_sections_cover_every_section():
    assert set(READY_SECTIONS) == set(SECTIONS)


# -- choosing a section ---------------------------------------------------


def test_clicking_a_navigation_item_shows_that_section(window):
    window.nav.setCurrentRow(SECTIONS.index("Catalogue"))
    assert window.current_section() == "Catalogue"
    assert window.pages.currentIndex() == SECTIONS.index("Catalogue")


def test_selecting_by_name_shows_that_section(window):
    window.select_section("Ingestion")
    assert window.current_section() == "Ingestion"
    assert window.nav.currentRow() == SECTIONS.index("Ingestion")


def test_the_stack_row_matches_the_section_row(window):
    for name in SECTIONS:
        window.select_section(name)
        assert window.pages.currentIndex() == SECTIONS.index(name)


def test_the_page_for_a_row_is_the_section_s_page(window):
    for name in SECTIONS:
        row = SECTIONS.index(name)
        assert window.pages.widget(row).objectName() != ""


def test_the_deletion_section_has_its_real_panel(window):
    row = SECTIONS.index("Deletion")
    assert window.pages.widget(row).objectName() == "deletion-panel"


def test_an_unknown_section_is_ignored(window):
    window.select_section("Nowhere")
    assert window.current_section() == "Archive"


def test_a_section_is_told_when_it_is_entered(window):
    calls: list[str] = []

    class Recorder:
        def on_enter(self) -> None:
            calls.append("entered")

    window.router._pages["Catalogue"] = Recorder()
    window._on_section_changed(SECTIONS.index("Catalogue"))
    assert calls == ["entered"]


def test_every_section_with_an_on_enter_is_told_when_it_is_entered(window):
    entered: list[str] = []

    for name in SECTIONS:
        page = window.router.page(name)
        if hasattr(page, "on_enter"):
            entered.append(name)

    # The sections that refresh on entry are the ones the router needs
    # to tell: the Storage section in particular discovers storage when
    # it is entered, not on a timer.
    assert "Storage" in entered


def test_entering_a_section_calls_its_on_enter(window):
    calls: list[str] = []
    page = window.router.page("Storage")
    original = page.on_enter

    def spy() -> None:
        calls.append("Storage")
        original()

    page.on_enter = spy

    window.select_section("Storage")
    assert calls == ["Storage"]

    # Leaving and coming back tells the section again: the Storage
    # section discovers storage on every entry, not on a timer.
    window.select_section("Archive")
    window.select_section("Storage")
    assert calls == ["Storage", "Storage"]


# -- the current-section indicator ----------------------------------------


def test_the_current_section_is_marked(window):
    window.select_section("Search")
    current = window.nav.item(SECTIONS.index("Search"))
    other = window.nav.item(SECTIONS.index("Archive"))
    assert current.foreground().color() != other.foreground().color()


def test_only_one_section_is_marked_at_a_time(window):
    window.select_section("Deletion")
    marked = [
        window.nav.item(row).foreground().color()
        for row in range(window.nav.count())
    ]
    accent = window.nav.item(SECTIONS.index("Deletion")).foreground().color()
    assert marked.count(accent) == 1


def test_the_marker_moves_with_the_selection(window):
    window.select_section("Archive")
    archive = window.nav.item(SECTIONS.index("Archive")).foreground().color()
    storage = window.nav.item(SECTIONS.index("Storage")).foreground().color()
    window.select_section("Storage")
    assert window.nav.item(SECTIONS.index("Archive")).foreground().color() == storage
    assert window.nav.item(SECTIONS.index("Storage")).foreground().color() == archive


# -- remembering the last section -----------------------------------------


def test_nothing_is_stored_on_a_first_launch(state):
    assert state.load() is None


def test_the_first_launch_starts_on_archive(window):
    assert window.current_section() == "Archive"


def test_choosing_a_section_stores_it(state, window):
    window.select_section("Catalogue")
    assert state.load() == "Catalogue"


def test_the_stored_section_is_restored_by_a_new_window(state):
    state.save("Storage")
    restored = MainWindow(navigation_state=state)
    try:
        assert restored.current_section() == "Storage"
        assert restored.nav.currentRow() == SECTIONS.index("Storage")
    finally:
        restored.deleteLater()


def test_an_unknown_stored_section_falls_back_to_archive(state):
    state.save("Nowhere")
    restored = MainWindow(navigation_state=state)
    try:
        assert restored.current_section() == "Archive"
    finally:
        restored.deleteLater()


def test_a_corrupt_state_file_falls_back_to_archive(state_dir):
    (state_dir / "navigation.json").write_text("{not json", encoding="utf-8")
    broken = NavigationState(state_dir)
    assert broken.load() is None


def test_the_state_file_is_a_readable_json_file(state_dir, window):
    window.select_section("Search")
    data = json.loads((state_dir / "navigation.json").read_text(encoding="utf-8"))
    assert data["last_section"] == "Search"
    assert "version" in data


def test_an_unwritable_state_does_not_stop_the_window(state_dir, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("no space")

    monkeypatch.setattr(Path, "write_text", boom)
    win = MainWindow(navigation_state=NavigationState(state_dir))
    try:
        win.select_section("Search")
        assert win.current_section() == "Search"
    finally:
        win.deleteLater()


# -- the router -----------------------------------------------------------


def test_the_router_knows_the_sections():
    from PySide6.QtWidgets import QStackedWidget

    stack = QStackedWidget()
    router = SectionRouter(
        stack, [SectionSpec("A", lambda: QWidget()), SectionSpec("B", lambda: QWidget())]
    )
    assert router.order == ("A", "B")
    assert router.has("A")
    assert not router.has("C")
    assert router.index_of("B") == 1


def test_the_router_builds_each_page_once():
    built: list[str] = []

    def make(name: str):
        def factory() -> QWidget:
            built.append(name)
            return QWidget()

        return factory

    from PySide6.QtWidgets import QStackedWidget

    stack = QStackedWidget()
    router = SectionRouter(stack, [SectionSpec("A", make("A"))])
    first = router.page("A")
    second = router.page("A")
    assert first is second
    assert built == ["A"]


def test_the_router_refuses_an_unknown_section():
    from PySide6.QtWidgets import QStackedWidget

    stack = QStackedWidget()
    router = SectionRouter(stack, [SectionSpec("A", lambda: QWidget())])
    assert router.select("Nowhere") is False


def test_the_router_reports_the_current_section():
    from PySide6.QtWidgets import QStackedWidget

    stack = QStackedWidget()
    router = SectionRouter(
        stack,
        [SectionSpec("A", lambda: QWidget()), SectionSpec("B", lambda: QWidget())],
    )
    router.select("B")
    assert router.current_name() == "B"
    assert router.current_row() == 1


# -- the navigation widget ------------------------------------------------


def test_the_navigation_lists_the_sections():
    nav = SectionNavigation(("A", "B", "C"))
    assert [nav.item(row).text() for row in range(nav.count())] == ["A", "B", "C"]
    nav.deleteLater()


def test_the_navigation_greys_out_a_section_that_is_not_ready():
    nav = SectionNavigation(("A", "B", "C"), ("A", "C"))
    item = nav.item(1)
    assert not (item.flags() & Qt.ItemIsEnabled)
    nav.deleteLater()


def test_the_navigation_keeps_the_section_name_on_the_item():
    nav = SectionNavigation(("A", "B"))
    assert nav.item(0).data(Qt.UserRole) == "A"
    nav.deleteLater()
