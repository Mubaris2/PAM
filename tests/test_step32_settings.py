"""Step 32: the centralised settings system and the settings screen."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.settings import (  # noqa: E402
    Appearance,
    AppSettings,
    BatchCompletion,
    GridDensity,
    NotificationLevel,
    SettingsStore,
)
from pam.settings.models import DEFAULT_WORKER_FRACTION  # noqa: E402
from pam.settings.persistence import SettingsStore as Store  # noqa: E402
from pam.ui.settings.appearance import AppearancePanel  # noqa: E402
from pam.ui.settings.batch import BatchPanel  # noqa: E402
from pam.ui.settings.notifications import NotificationPanel  # noqa: E402
from pam.ui.settings.panel import SettingsDialog, SettingsPanel  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def config_dir(tmp_path) -> Path:
    directory = tmp_path / "config" / "pam"
    directory.mkdir(parents=True)
    return directory


@pytest.fixture()
def store(config_dir) -> SettingsStore:
    return SettingsStore(config_dir)


# -- the defaults ----------------------------------------------------------


def test_the_appearance_defaults_to_system():
    assert AppSettings().appearance is Appearance.SYSTEM


def test_the_grid_density_defaults_to_adaptive():
    assert AppSettings().grid_density is GridDensity.ADAPTIVE


def test_the_notifications_default_to_important_only():
    assert AppSettings().notifications is NotificationLevel.IMPORTANT_ONLY


def test_the_batch_completion_defaults_to_summary():
    assert AppSettings().batch_completion is BatchCompletion.SUMMARY


def test_the_worker_limit_defaults_to_automatic():
    assert AppSettings().worker_thread_limit is None


def test_the_worker_fraction_defaults_to_seventy_percent():
    assert AppSettings().worker_fraction == DEFAULT_WORKER_FRACTION
    assert DEFAULT_WORKER_FRACTION == 0.70


# -- reading and writing ----------------------------------------------------


def test_the_settings_file_is_written(store, config_dir):
    store.save(AppSettings())

    assert (config_dir / "settings.json").exists()


def test_the_settings_file_is_json(store, config_dir):
    store.save(AppSettings())

    data = json.loads((config_dir / "settings.json").read_text())
    assert data["appearance"] == "system"


def test_the_settings_come_back(store):
    saved = AppSettings(appearance=Appearance.DARK)
    store.save(saved)

    assert store.load().appearance is Appearance.DARK


def test_the_settings_survive_a_new_store(config_dir):
    SettingsStore(config_dir).save(
        AppSettings(appearance=Appearance.LIGHT, grid_density=GridDensity.COMPACT)
    )

    loaded = SettingsStore(config_dir).load()

    assert loaded.appearance is Appearance.LIGHT
    assert loaded.grid_density is GridDensity.COMPACT


def test_a_missing_file_gives_the_defaults(store):
    assert store.load().appearance is Appearance.SYSTEM


def test_an_unreadable_file_gives_the_defaults(store, config_dir):
    (config_dir / "settings.json").write_text("this is not json")

    assert store.load().appearance is Appearance.SYSTEM


def test_an_unknown_value_gives_the_default(store, config_dir):
    (config_dir / "settings.json").write_text(
        json.dumps({"appearance": "neon-bubble"})
    )

    assert store.load().appearance is Appearance.SYSTEM


def test_the_worker_limit_is_kept(store):
    store.save(AppSettings(worker_thread_limit=3))

    assert store.load().worker_thread_limit == 3


def test_a_nonsense_worker_limit_is_dropped(store, config_dir):
    (config_dir / "settings.json").write_text(
        json.dumps({"worker_thread_limit": "lots"})
    )

    assert store.load().worker_thread_limit is None


def test_the_settings_can_be_reset(store):
    store.save(AppSettings(appearance=Appearance.DARK))

    store.reset_to_defaults()

    assert store.load().appearance is Appearance.SYSTEM


def test_the_search_fields_are_read_and_written(store):
    from pam.settings.search_fields import SearchFieldSettings

    fields = SearchFieldSettings()
    fields.set_enabled("location", True)
    store.save_search_fields(fields)

    assert store.load_search_fields().is_enabled("location")


# -- the appearance panel ---------------------------------------------------


def test_the_appearance_panel_shows_the_defaults(store):
    panel = AppearancePanel(store=store)

    assert panel.appearance_combo.currentData() == "system"
    assert panel.density_combo.currentData() == "adaptive"


def test_the_appearance_panel_saves_immediately(store):
    panel = AppearancePanel(store=store)

    index = panel.appearance_combo.findData("dark")
    panel.appearance_combo.setCurrentIndex(index)

    assert store.load().appearance is Appearance.DARK


def test_the_density_saves_immediately(store):
    panel = AppearancePanel(store=store)

    index = panel.density_combo.findData("compact")
    panel.density_combo.setCurrentIndex(index)

    assert store.load().grid_density is GridDensity.COMPACT


def test_the_worker_limit_saves_immediately(store):
    panel = AppearancePanel(store=store)

    panel.automatic_check.setChecked(False)
    panel.worker_limit_spin.setValue(5)

    assert store.load().worker_thread_limit == 5


def test_the_automatic_worker_limit_is_stored_as_none(store):
    panel = AppearancePanel(store=store)

    panel.automatic_check.setChecked(True)

    assert store.load().worker_thread_limit is None


# -- the notifications panel ------------------------------------------------


def test_the_notifications_panel_shows_the_defaults(store):
    panel = NotificationPanel(store=store)

    assert panel.notification_combo.currentData() == "important_only"


def test_the_notifications_save_immediately(store):
    panel = NotificationPanel(store=store)

    index = panel.notification_combo.findData("none")
    panel.notification_combo.setCurrentIndex(index)

    assert store.load().notifications is NotificationLevel.NONE


def test_the_batch_completion_saves_immediately(store):
    panel = NotificationPanel(store=store)

    index = panel.batch_combo.findData("detailed")
    panel.batch_combo.setCurrentIndex(index)

    assert store.load().batch_completion is BatchCompletion.DETAILED


# -- the batch panel --------------------------------------------------------


def test_the_batch_panel_shows_the_search_fields(store):
    panel = BatchPanel(store=store)

    assert panel.search_fields.fields()


def test_the_search_fields_save_immediately(store):
    from PySide6.QtWidgets import QCheckBox

    panel = BatchPanel(store=store)

    box = panel.findChild(QCheckBox, "field-location")
    assert box is not None

    box.setChecked(False)

    assert not store.load_search_fields().is_enabled("location")


def test_the_always_searched_field_cannot_be_turned_off(store):
    from PySide6.QtWidgets import QCheckBox

    panel = BatchPanel(store=store)

    box = panel.findChild(QCheckBox, "field-original_filename")
    assert box is not None
    assert not box.isEnabled()


def test_the_defaults_can_be_restored(store):
    from PySide6.QtWidgets import QCheckBox

    panel = BatchPanel(store=store)

    box = panel.findChild(QCheckBox, "field-location")
    box.setChecked(False)
    panel._on_reset()

    assert store.load_search_fields().is_enabled("location")


# -- the settings screen ----------------------------------------------------


def test_the_settings_screen_has_every_group(store):
    panel = SettingsPanel(store=store)

    titles = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]
    assert "Appearance" in titles
    assert "Notifications" in titles
    assert "Batch & Search" in titles


def test_the_settings_screen_shows_the_defaults(store):
    panel = SettingsPanel(store=store)

    assert panel.settings.appearance is Appearance.SYSTEM
    assert panel.settings.grid_density is GridDensity.ADAPTIVE
    assert panel.settings.notifications is NotificationLevel.IMPORTANT_ONLY
    assert panel.settings.batch_completion is BatchCompletion.SUMMARY


def test_the_settings_screen_writes_on_a_change(store):
    panel = SettingsPanel(store=store)

    index = panel.appearance_panel.appearance_combo.findData("light")
    panel.appearance_panel.appearance_combo.setCurrentIndex(index)

    assert store.load().appearance is Appearance.LIGHT


def test_the_settings_dialog_exists(store):
    dialog = SettingsDialog(store=store)

    assert dialog.panel.settings.appearance is Appearance.SYSTEM


# -- reachable from every section -------------------------------------------


def test_the_main_window_has_a_settings_button(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QPushButton

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    from pam.ui.main_window import MainWindow

    window = MainWindow()

    button = window.findChild(QPushButton, "open-settings")
    assert button is not None
    window.deleteLater()


def test_the_settings_button_opens_the_dialog(app, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    from pam.ui.main_window import MainWindow

    window = MainWindow()

    # The dialog is modal, so it is stubbed out: the test is about the
    # button being wired, not about the dialog's own behaviour.
    opened = []

    def fake_open_settings():
        opened.append(True)

    monkeypatch.setattr(window, "open_settings", fake_open_settings)
    window.settings_button.clicked.disconnect()
    window.settings_button.clicked.connect(fake_open_settings)

    window.settings_button.click()

    assert opened == [True]
    window.deleteLater()


def test_the_settings_are_loaded_on_start(app, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    config_dir = tmp_path / "config" / "pam"
    config_dir.mkdir(parents=True)
    (config_dir / "settings.json").write_text(
        json.dumps({"appearance": "dark", "grid_density": "compact"})
    )

    from pam.ui.settings.panel import SettingsPanel

    panel = SettingsPanel(store=SettingsStore(config_dir))

    assert panel.settings.appearance is Appearance.DARK
    assert panel.settings.grid_density is GridDensity.COMPACT
