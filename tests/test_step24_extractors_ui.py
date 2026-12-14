"""Step 24: metadata extractor management UI."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.db.schema import Database  # noqa: E402
from pam.media.models import MediaType  # noqa: E402
from pam.metadata.installation import (  # noqa: E402
    ExtractorSettings,
    ExtractorSettingsStore,
    ReExtractor,
    ToolInspector,
    ToolPackage,
    ToolStatus,
    detect_distribution,
)
from pam.metadata.models import (  # noqa: E402
    ExtractorStatus,
    ExtractionResult,
    FieldValue,
)
from pam.metadata.registry import ExtractorRegistry  # noqa: E402
from pam.ui.ingestion.extractors_panel import ExtractorPanel  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "pam.db")
    database.connect()
    database.migrate()
    yield database
    database.close()


@pytest.fixture()
def config_dir(tmp_path):
    return tmp_path / "config"


class StubExtractor:
    """An extractor that answers from a script instead of a real tool."""

    def __init__(self, name, available=True, media_types=(MediaType.IMAGE,)):
        self.name = name
        self.executable = name
        self.description = f"stub {name}"
        self.media_types = media_types
        self.enabled = True
        self._available = available
        self.calls: list[str] = []

    def is_available(self):
        return self._available

    def version(self):
        return "1.0" if self._available else None

    def info(self):
        from pam.metadata.models import ExtractorInfo

        return ExtractorInfo(
            name=self.name,
            executable=self.executable,
            description=self.description,
            media_types=self.media_types,
            available=self._available,
            version=self.version(),
            detail=None if self._available else f"{self.executable} was not found",
        )

    def extract(self, path):
        self.calls.append(str(path))
        if not self._available:
            return ExtractionResult(
                path=str(path),
                extractor=self.name,
                status=ExtractorStatus.UNAVAILABLE,
                media_type=MediaType.IMAGE,
                detail="missing",
            )
        return ExtractionResult(
            path=str(path),
            extractor=self.name,
            status=ExtractorStatus.OK,
            media_type=MediaType.IMAGE,
            fields=[
                FieldValue.from_raw(
                    "Title", f"title from {self.name}", extractor=self.name
                )
            ],
        )


# -- the installation hints ------------------------------------------------


def test_detect_distribution_reads_os_release(tmp_path):
    path = tmp_path / "os-release"
    path.write_text('ID=linuxmint\nID_LIKE="ubuntu debian"\n', encoding="utf-8")
    assert detect_distribution(path) == "debian"


def test_detect_distribution_handles_missing_file(tmp_path):
    assert detect_distribution(tmp_path / "nope") == "unknown"


def test_tool_status_install_hint_names_the_package():
    tools = {
        "exiftool": ToolPackage(
            executable="exiftool",
            debian="libimage-exiftool-perl",
            arch="perl-image-exiftool",
            fedora="perl-Image-ExifTool",
        )
    }
    inspector = ToolInspector(tools=tools, distribution="debian")
    status = inspector.status("exiftool")
    if status.available:
        assert status.install_hint == ""
    else:
        assert "libimage-exiftool-perl" in status.install_hint
        assert "apt install" in status.install_hint


def test_install_hint_is_empty_when_installed(monkeypatch):
    monkeypatch.setattr("pam.metadata.installation.shutil.which", lambda _: "/usr/bin/x")
    inspector = ToolInspector(distribution="debian")
    status = inspector.status("ffprobe")
    assert status.available is True
    assert status.install_hint == ""


def test_package_for_distribution():
    package = ToolPackage("x", debian="debian-x", arch="arch-x", fedora="fedora-x")
    assert package.package_for("arch") == "arch-x"
    assert package.package_for("fedora") == "fedora-x"
    assert package.package_for("debian") == "debian-x"


# -- the enabled/disabled setting -------------------------------------------


def test_settings_round_trip(tmp_path):
    store = ExtractorSettingsStore(tmp_path)
    assert store.is_enabled("exiftool") is True
    store.set_enabled("exiftool", False)
    assert store.is_enabled("exiftool") is False
    assert ExtractorSettingsStore(tmp_path).is_enabled("exiftool") is False
    store.set_enabled("exiftool", True)
    assert store.is_enabled("exiftool") is True


def test_settings_survive_a_broken_file(tmp_path):
    (tmp_path / "extractors.json").write_text("{not json", encoding="utf-8")
    store = ExtractorSettingsStore(tmp_path)
    assert store.load().is_enabled("exiftool") is True


def test_apply_to_registry(tmp_path):
    registry = ExtractorRegistry([StubExtractor("a"), StubExtractor("b")])
    store = ExtractorSettingsStore(tmp_path)
    store.set_enabled("a", False)
    store.apply_to(registry)
    assert registry.is_enabled("a") is False
    assert registry.is_enabled("b") is True


# -- the panel ---------------------------------------------------------------


def test_panel_shows_both_extractors(db, config_dir):
    panel = ExtractorPanel(
        database=db,
        registry=ExtractorRegistry(
            [StubExtractor("exiftool"), StubExtractor("ffprobe")]
        ),
        settings_store=ExtractorSettingsStore(config_dir),
        inspector=ToolInspector(distribution="debian"),
    )
    assert set(panel._rows) == {"exiftool", "ffprobe"}
    for name in ("exiftool", "ffprobe"):
        row = panel._rows[name]
        assert row.enabled_box.isChecked() is True
        assert row.availability.text() in {"installed", "not installed"}


def test_panel_toggles_enabled_state(db, config_dir):
    panel = ExtractorPanel(
        database=db,
        registry=ExtractorRegistry(
            [StubExtractor("exiftool"), StubExtractor("ffprobe")]
        ),
        settings_store=ExtractorSettingsStore(config_dir),
        inspector=ToolInspector(distribution="debian"),
    )
    panel._rows["exiftool"].enabled_box.setChecked(False)
    assert panel.is_enabled("exiftool") is False
    assert ExtractorSettingsStore(config_dir).is_enabled("exiftool") is False

    panel._rows["exiftool"].enabled_box.setChecked(True)
    assert panel.is_enabled("exiftool") is True


def test_unavailable_extractor_shows_a_hint(db, config_dir):
    panel = ExtractorPanel(
        database=db,
        registry=ExtractorRegistry(
            [StubExtractor("exiftool", available=False), StubExtractor("ffprobe")]
        ),
        settings_store=ExtractorSettingsStore(config_dir),
        inspector=ToolInspector(distribution="debian"),
    )
    row = panel._rows["exiftool"]
    assert row.availability.text() == "not installed"
    assert row.hint.text() != ""
    assert "exiftool" in row.hint.text()


def test_panel_never_installs_anything(db, config_dir, monkeypatch):
    def explode(*args, **kwargs):  # pragma: no cover - must never run
        raise AssertionError("PAM must not install packages")

    monkeypatch.setattr("subprocess.run", explode)
    monkeypatch.setattr("os.system", explode)

    panel = ExtractorPanel(
        database=db,
        registry=ExtractorRegistry([StubExtractor("exiftool", available=False)]),
        settings_store=ExtractorSettingsStore(config_dir),
        inspector=ToolInspector(distribution="debian"),
    )
    assert panel._rows["exiftool"].hint.text() != ""


# -- re-extraction -----------------------------------------------------------


def _register_image(db, tmp_path, name="photo.jpg"):
    from pam.media.repository import MediaService

    path = tmp_path / name
    path.write_bytes(b"image bytes")
    media, _ = MediaService(db.connect()).register_file(
        path, "a" * 64, size_bytes=len(b"image bytes")
    )
    return media, path


def test_reextract_runs_the_enabled_extractors(db, tmp_path, config_dir):
    media, path = _register_image(db, tmp_path)
    extractor = StubExtractor("exiftool")
    registry = ExtractorRegistry([extractor])
    re_extractor = ReExtractor(db.connect(), registry=registry)

    result = re_extractor.re_extract(media.media_id)
    assert result.failed is False
    assert result.fields_written == 1
    assert extractor.calls == [str(path)]


def test_reextract_skips_a_disabled_extractor(db, tmp_path, config_dir):
    media, _ = _register_image(db, tmp_path)
    extractor = StubExtractor("exiftool")
    extractor.enabled = False
    registry = ExtractorRegistry([extractor])
    re_extractor = ReExtractor(db.connect(), registry=registry)

    result = re_extractor.re_extract(media.media_id)
    assert extractor.calls == []
    assert result.fields_written == 0


def test_reextract_keeps_user_corrections(db, tmp_path):
    from pam.metadata.overrides import OverrideStore

    media, _ = _register_image(db, tmp_path)
    OverrideStore(db.connect()).set_override(media.media_id, "Title", "mine")
    registry = ExtractorRegistry([StubExtractor("exiftool")])
    ReExtractor(db.connect(), registry=registry).re_extract(media.media_id)

    from pam.metadata.merge import MetadataMerger

    merged = MetadataMerger(db.connect()).merge(media.media_id)
    assert merged.value("Title") == "mine"


def test_reextract_reports_a_missing_file(db, tmp_path):
    from pam.media.repository import MediaService

    path = tmp_path / "gone.jpg"
    path.write_bytes(b"x")
    media, _ = MediaService(db.connect()).register_file(path, "b" * 64)
    path.unlink()

    result = ReExtractor(db.connect(), registry=ExtractorRegistry()).re_extract(
        media.media_id
    )
    assert result.failed is True
    assert "not reachable" in result.detail


def test_panel_reextract_button_runs_for_selected_media(db, tmp_path, config_dir):
    media, _ = _register_image(db, tmp_path)
    extractor = StubExtractor("exiftool")
    panel = ExtractorPanel(
        database=db,
        registry=ExtractorRegistry([extractor]),
        settings_store=ExtractorSettingsStore(config_dir),
        inspector=ToolInspector(distribution="debian"),
        re_extractor=ReExtractor(db.connect(), registry=ExtractorRegistry([extractor])),
    )
    panel.media_list.item(0).setSelected(True)
    results = panel.reextract_selected()
    assert len(results) == 1
    assert extractor.calls != []
