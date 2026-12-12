"""Step 23: optical media ingestion with the imaging fallback."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.ingestion.imaging import (  # noqa: E402
    CommandResult,
    DdrescueImager,
    ImageExtractor,
    ImagingStatus,
    parse_bad_sectors,
    parse_final_summary,
    parse_progress,
)
from pam.ingestion.optical import (  # noqa: E402
    ExtractionMethod,
    OpticalIngestor,
    OpticalMedia,
    OpticalMediaDetector,
    OpticalMediaKind,
)
from pam.ui.ingestion.optical_panel import OpticalPanel  # noqa: E402


@pytest.fixture(scope="session")
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


class FakeRunner:
    """A command runner that answers from a script instead of a disc."""

    def __init__(self, lines=(), returncode=0, stdout="", stderr=""):
        self.lines = list(lines)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.commands: list[list[str]] = []

    def run(self, command, timeout=None):
        self.commands.append(list(command))
        return CommandResult(
            returncode=self.returncode, stdout=self.stdout, stderr=self.stderr
        )

    def run_streaming(self, command, timeout=None, on_line=None):
        self.commands.append(list(command))
        for line in self.lines:
            if on_line is not None:
                on_line(line)
        return CommandResult(
            returncode=self.returncode, stdout=self.stdout, stderr=self.stderr
        )

    def write_image(self, command, size: int = 2048) -> None:
        """Pretend the tool created the image file."""
        for part in command:
            if part.endswith(".img"):
                Path(part).write_bytes(b"x" * size)
                return


# --------------------------------------------------------------------------
# Reading ddrescue's output
# --------------------------------------------------------------------------


class TestProgressParsing:
    def test_a_progress_line_gives_the_numbers(self) -> None:
        line = "    2048kB copied at 1024kB/s, 2048kB/2048kB (100%)"

        copied, total, percent = parse_progress(line)

        assert copied == 2048 * 1024
        assert total == 2048 * 1024
        assert percent == 100

    def test_a_half_read_line_gives_the_percent(self) -> None:
        line = "     512kB copied at  256kB/s,  512kB/2048kB ( 25%)"

        copied, total, percent = parse_progress(line)

        assert copied == 512 * 1024
        assert total == 2048 * 1024
        assert percent == 25

    def test_a_line_that_is_not_progress_is_ignored(self) -> None:
        assert parse_progress("ddrescue: no target device given") is None

    def test_bad_sectors_are_counted(self) -> None:
        assert parse_bad_sectors("     2048 bad blocks") == 2048

    def test_a_line_without_bad_blocks_gives_nothing(self) -> None:
        assert parse_bad_sectors("nothing to see here") is None

    def test_the_final_summary_is_read(self) -> None:
        copied, errors = parse_final_summary("2048kB copied, 0 errors")

        assert copied == 2048 * 1024
        assert errors == 0

    def test_the_final_summary_counts_the_errors(self) -> None:
        copied, errors = parse_final_summary("1024kB copied, 3 errors")

        assert errors == 3


# --------------------------------------------------------------------------
# The imager
# --------------------------------------------------------------------------


class TestDdrescueImager:
    def test_it_reports_when_the_tool_is_missing(self, tmp_path) -> None:
        imager = DdrescueImager(executable="no-such-ddrescue")

        result = imager.image("/dev/sr0", tmp_path / "disc.img")

        assert result.status is ImagingStatus.UNAVAILABLE
        assert not result.is_usable
        assert "not installed" in result.detail

    def test_it_reports_when_the_tool_is_missing_in_words(self) -> None:
        imager = DdrescueImager(executable="no-such-ddrescue")

        result = imager.image("/dev/sr0", "/tmp/disc.img")

        assert "ddrescue is not installed" in result.describe()

    def test_a_successful_imaging_is_usable(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner(lines=["2048kB copied, 0 errors"])
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command)
            return FakeRunner.run_streaming(runner, command, timeout, on_line)

        runner.run_streaming = streaming  # type: ignore[assignment]

        result = imager.image("/dev/sr0", tmp_path / "disc.img")

        assert result.status is ImagingStatus.CREATED
        assert result.is_usable
        assert result.is_complete

    def test_a_partial_imaging_is_still_usable(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner(
            lines=["     2048 bad blocks", "2048kB copied, 3 errors"]
        )
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command)
            return FakeRunner.run_streaming(runner, command, timeout, on_line)

        runner.run_streaming = streaming  # type: ignore[assignment]

        result = imager.image("/dev/sr0", tmp_path / "disc.img")

        assert result.status is ImagingStatus.PARTIAL
        assert result.is_usable
        assert not result.is_complete
        assert result.bad_sectors == 2048

    def test_a_failed_imaging_is_not_usable(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner(returncode=1, stderr="no such device")
        imager = DdrescueImager(runner=runner)

        result = imager.image("/dev/sr0", tmp_path / "disc.img")

        assert result.status is ImagingStatus.FAILED
        assert not result.is_usable

    def test_the_progress_is_reported(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner(lines=["    2048kB copied at 1024kB/s, 2048kB/2048kB (100%)"])
        imager = DdrescueImager(runner=runner)
        seen: list[tuple[int, int, int]] = []

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command)
            return FakeRunner.run_streaming(runner, command, timeout, on_line)

        runner.run_streaming = streaming  # type: ignore[assignment]

        imager.image(
            "/dev/sr0",
            tmp_path / "disc.img",
            on_progress=lambda copied, total, percent: seen.append(
                (copied, total, percent)
            ),
        )

        assert seen
        assert seen[0][2] == 100

    def test_the_command_asks_ddrescue_to_skip_the_bad_sectors(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner()
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            return FakeRunner.run_streaming(runner, command, timeout, on_line)

        runner.run_streaming = streaming  # type: ignore[assignment]

        imager.image("/dev/sr0", tmp_path / "disc.img")

        command = runner.commands[0]
        assert command[0] == "ddrescue"
        assert "-f" in command
        assert "-r" in command

    def test_the_recovery_log_is_asked_for(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner()
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            return FakeRunner.run_streaming(runner, command, timeout, on_line)

        runner.run_streaming = streaming  # type: ignore[assignment]

        result = imager.image(
            "/dev/sr0", tmp_path / "disc.img", log=tmp_path / "log.txt"
        )

        assert result.log_path == tmp_path / "log.txt"
        assert str(tmp_path / "log.txt") in runner.commands[0]

    def test_the_recovered_share_is_reported(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner()
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            if on_line is not None:
                on_line("     512kB copied at 256kB/s,  512kB/2048kB ( 25%)")
            return CommandResult(returncode=0)

        runner.run_streaming = streaming  # type: ignore[assignment]

        result = imager.image("/dev/sr0", tmp_path / "disc.img")

        assert 0.0 < result.success_ratio < 1.0


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------


class TestOpticalMediaDetector:
    def _make_sysfs(self, root: Path, name: str, removable: str = "1") -> None:
        entry = root / name
        (entry / "device").mkdir(parents=True, exist_ok=True)
        (entry / "removable").write_text(removable)

    def test_an_optical_drive_is_found(self, tmp_path) -> None:
        sys_block = tmp_path / "sys"
        self._make_sysfs(sys_block, "sr0")
        (tmp_path / "dev").mkdir(parents=True, exist_ok=True)
        (tmp_path / "dev" / "sr0").write_text("")
        detector = OpticalMediaDetector(
            sys_block=sys_block, dev_root=tmp_path / "dev"
        )

        found = detector.detect()

        assert len(found) == 1
        assert found[0].device_path.endswith("sr0")

    def test_a_fixed_disk_is_not_optical(self, tmp_path) -> None:
        sys_block = tmp_path / "sys"
        self._make_sysfs(sys_block, "sda", removable="0")
        (tmp_path / "dev").mkdir(parents=True, exist_ok=True)
        (tmp_path / "dev" / "sda").write_text("")
        detector = OpticalMediaDetector(
            sys_block=sys_block, dev_root=tmp_path / "dev"
        )

        assert detector.detect() == []

    def test_a_drive_without_a_device_node_is_ignored(self, tmp_path) -> None:
        sys_block = tmp_path / "sys"
        self._make_sysfs(sys_block, "sr0")
        detector = OpticalMediaDetector(
            sys_block=sys_block, dev_root=tmp_path / "dev"
        )

        assert detector.detect() == []

    def test_a_blu_ray_drive_is_its_own_kind(self, tmp_path) -> None:
        sys_block = tmp_path / "sys"
        self._make_sysfs(sys_block, "bd0")
        (tmp_path / "dev").mkdir(parents=True, exist_ok=True)
        (tmp_path / "dev" / "bd0").write_text("")
        detector = OpticalMediaDetector(
            sys_block=sys_block, dev_root=tmp_path / "dev"
        )

        found = detector.detect()

        assert found[0].kind is OpticalMediaKind.BD

    def test_a_disc_is_named_after_its_label(self, tmp_path) -> None:
        sys_block = tmp_path / "sys"
        self._make_sysfs(sys_block, "sr0")
        (sys_block / "sr0" / "label").write_text("HOLIDAY")
        (tmp_path / "dev").mkdir(parents=True, exist_ok=True)
        (tmp_path / "dev" / "sr0").write_text("")
        detector = OpticalMediaDetector(
            sys_block=sys_block, dev_root=tmp_path / "dev"
        )

        found = detector.detect()

        assert found[0].name == "HOLIDAY"


# --------------------------------------------------------------------------
# The workflow
# --------------------------------------------------------------------------


class TestOpticalIngestor:
    def _media(self, mount: Path | None = None) -> OpticalMedia:
        return OpticalMedia(
            device_path="/dev/sr0",
            mount_path=str(mount) if mount else None,
            label="TEST",
            kind=OpticalMediaKind.CD,
        )

    def test_a_healthy_disc_is_read_directly(self, tmp_path) -> None:
        mount = tmp_path / "disc"
        mount.mkdir()
        (mount / "a.jpg").write_bytes(b"image")
        ingestor = OpticalIngestor()

        report = ingestor.ingest(self._media(mount), tmp_path / "out")

        assert report.method is ExtractionMethod.DIRECT
        assert len(report.direct_files) == 1
        assert report.direct_files[0].name == "a.jpg"

    def test_direct_read_files_are_copied(self, tmp_path) -> None:
        mount = tmp_path / "disc"
        mount.mkdir()
        (mount / "a.jpg").write_bytes(b"image")
        ingestor = OpticalIngestor()

        report = ingestor.ingest(self._media(mount), tmp_path / "out")

        assert report.direct_files[0].exists()
        assert report.direct_files[0].read_bytes() == b"image"

    def test_a_disc_that_is_not_mounted_is_not_read_directly(self, tmp_path) -> None:
        ingestor = OpticalIngestor(
            imager=DdrescueImager(executable="no-such-ddrescue")
        )

        report = ingestor.ingest(self._media(None), tmp_path / "out")

        assert report.method is ExtractionMethod.NONE
        assert report.errors

    def test_a_damaged_disc_falls_back_to_imaging(self, tmp_path, monkeypatch) -> None:
        """The exercise from Learning.md: direct fails, imaging succeeds."""
        mount = tmp_path / "disc"
        mount.mkdir()
        # A file that cannot be copied: the read is not reliable.
        (mount / "a.jpg").write_bytes(b"image")

        class BrokenCopy:
            @staticmethod
            def copy2(*_args, **_kwargs):
                raise OSError("the disc is damaged")

        monkeypatch.setattr("pam.ingestion.optical.shutil.copy2", BrokenCopy.copy2)

        runner = FakeRunner()
        imager = DdrescueImager(runner=runner)
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            return CommandResult(returncode=0)

        imager.runner.run_streaming = streaming  # type: ignore[assignment]

        class StubExtractor:
            def extract(self, image, destination):
                target = Path(destination)
                target.mkdir(parents=True, exist_ok=True)
                recovered = target / "rescued.jpg"
                recovered.write_bytes(b"rescued")
                return [recovered], []

        ingestor = OpticalIngestor(
            imager=imager, extractor=StubExtractor()
        )

        report = ingestor.ingest(self._media(mount), tmp_path / "out")

        assert report.method is ExtractionMethod.IMAGE
        assert len(report.image_files) == 1
        assert report.image_files[0].name == "rescued.jpg"

    def test_the_report_says_which_method_was_used(self, tmp_path) -> None:
        mount = tmp_path / "disc"
        mount.mkdir()
        (mount / "a.jpg").write_bytes(b"image")
        ingestor = OpticalIngestor()

        report = ingestor.ingest(self._media(mount), tmp_path / "out")

        assert "read directly" in report.describe()

    def test_direct_and_image_files_are_kept_apart(self, tmp_path, monkeypatch) -> None:
        mount = tmp_path / "disc"
        mount.mkdir()
        (mount / "a.jpg").write_bytes(b"image")

        class BrokenCopy:
            @staticmethod
            def copy2(*_args, **_kwargs):
                raise OSError("the disc is damaged")

        monkeypatch.setattr("pam.ingestion.optical.shutil.copy2", BrokenCopy.copy2)
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )

        runner = FakeRunner()
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            return CommandResult(returncode=0)

        imager.runner.run_streaming = streaming  # type: ignore[assignment]

        class StubExtractor:
            def extract(self, image, destination):
                target = Path(destination)
                target.mkdir(parents=True, exist_ok=True)
                recovered = target / "rescued.jpg"
                recovered.write_bytes(b"rescued")
                return [recovered], []

        ingestor = OpticalIngestor(imager=imager, extractor=StubExtractor())
        report = ingestor.ingest(self._media(mount), tmp_path / "out")

        assert report.direct_files == []
        assert len(report.image_files) == 1
        assert report.files == report.image_files

    def test_the_unreadable_parts_are_reported(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner(lines=["     2048 bad blocks"])
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            for line in runner.lines:
                if on_line is not None:
                    on_line(line)
            return CommandResult(returncode=0)

        runner.run_streaming = streaming  # type: ignore[assignment]

        class StubExtractor:
            def extract(self, image, destination):
                target = Path(destination)
                target.mkdir(parents=True, exist_ok=True)
                recovered = target / "rescued.jpg"
                recovered.write_bytes(b"rescued")
                return [recovered], []

        ingestor = OpticalIngestor(imager=imager, extractor=StubExtractor())
        report = ingestor.ingest(self._media(None), tmp_path / "out")

        assert report.unreadable
        assert "sector" in report.unreadable[0]

    def test_imaging_can_be_forced(self, tmp_path, monkeypatch) -> None:
        mount = tmp_path / "disc"
        mount.mkdir()
        (mount / "a.jpg").write_bytes(b"image")
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner()
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            return FakeRunner.run_streaming(runner, command, timeout, on_line)

        runner.run_streaming = streaming  # type: ignore[assignment]

        class StubExtractor:
            def extract(self, image, destination):
                target = Path(destination)
                target.mkdir(parents=True, exist_ok=True)
                recovered = target / "rescued.jpg"
                recovered.write_bytes(b"rescued")
                return [recovered], []

        ingestor = OpticalIngestor(imager=imager, extractor=StubExtractor())
        report = ingestor.ingest(
            self._media(mount), tmp_path / "out", force_imaging=True
        )

        assert report.method is ExtractionMethod.IMAGE

    def test_the_imaging_progress_is_reported(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/ddrescue"
        )
        runner = FakeRunner(lines=["    2048kB copied at 1024kB/s, 2048kB/2048kB (100%)"])
        imager = DdrescueImager(runner=runner)

        def streaming(command, timeout=None, on_line=None):
            runner.write_image(command, size=1024)
            for line in runner.lines:
                if on_line is not None:
                    on_line(line)
            return CommandResult(returncode=0)

        runner.run_streaming = streaming  # type: ignore[assignment]
        ingestor = OpticalIngestor(imager=imager)
        seen: list[tuple[int, int, int]] = []

        ingestor.ingest(
            self._media(None),
            tmp_path / "out",
            on_progress=lambda copied, total, percent: seen.append(
                (copied, total, percent)
            ),
        )

        assert seen


# --------------------------------------------------------------------------
# Taking files out of an image
# --------------------------------------------------------------------------


class TestImageExtractor:
    def test_the_files_are_taken_out(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "disc.img"
        image.write_bytes(b"image")

        class Stub:
            @staticmethod
            def run(command, timeout=None):
                destination = Path(command[command.index("-C") + 1])
                (destination / "photos").mkdir(parents=True, exist_ok=True)
                (destination / "photos" / "a.jpg").write_bytes(b"x")
                return CommandResult(returncode=0)

        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: "/usr/bin/bsdtar"
        )
        extractor = ImageExtractor(runner=Stub())

        found, errors = extractor.extract(image, tmp_path / "out")

        assert [p.name for p in found] == ["a.jpg"]

    def test_a_missing_tool_is_reported(self, tmp_path, monkeypatch) -> None:
        image = tmp_path / "disc.img"
        image.write_bytes(b"image")
        monkeypatch.setattr(
            "pam.ingestion.imaging.shutil.which", lambda name: None
        )
        extractor = ImageExtractor(runner=FakeRunner())

        found, errors = extractor.extract(image, tmp_path / "out")

        assert found == []
        assert errors


# --------------------------------------------------------------------------
# The panel
# --------------------------------------------------------------------------


class TestOpticalPanel:
    def test_the_panel_starts_with_no_discs(self, app, tmp_path) -> None:
        detector = OpticalMediaDetector(
            sys_block=tmp_path / "sys", dev_root=tmp_path / "dev"
        )
        panel = OpticalPanel(detector=detector)

        assert panel.disc_combo.count() == 0
        assert not panel.read_button.isEnabled()

    def test_a_found_disc_is_listed(self, app, tmp_path) -> None:
        sys_block = tmp_path / "sys"
        entry = sys_block / "sr0"
        (entry / "device").mkdir(parents=True)
        (entry / "removable").write_text("1")
        (tmp_path / "dev").mkdir()
        (tmp_path / "dev").mkdir(parents=True, exist_ok=True)
        (tmp_path / "dev" / "sr0").write_text("")
        detector = OpticalMediaDetector(
            sys_block=sys_block, dev_root=tmp_path / "dev"
        )
        panel = OpticalPanel(detector=detector)

        assert panel.disc_combo.count() == 1
        assert panel.read_button.isEnabled()

    def test_the_report_is_shown(self, app, tmp_path) -> None:
        detector = OpticalMediaDetector(
            sys_block=tmp_path / "sys", dev_root=tmp_path / "dev"
        )
        panel = OpticalPanel(detector=detector)

        from pam.ingestion.optical import OpticalExtractionReport

        media = OpticalMedia(device_path="/dev/sr0", label="TEST")
        report = OpticalExtractionReport(media=media)
        report.direct_files = [Path("/tmp/a.jpg")]
        report.method = ExtractionMethod.DIRECT

        panel.show_report(report)

        assert panel.direct_list.count() == 1
        assert panel.direct_list.item(0).text() == "a.jpg"

    def test_the_unreadable_parts_are_shown(self, app, tmp_path) -> None:
        detector = OpticalMediaDetector(
            sys_block=tmp_path / "sys", dev_root=tmp_path / "dev"
        )
        panel = OpticalPanel(detector=detector)

        from pam.ingestion.optical import OpticalExtractionReport

        report = OpticalExtractionReport(media=OpticalMedia(device_path="/dev/sr0"))
        report.unreadable = ["2048 sectors could not be read."]

        panel.show_report(report)

        assert "2048 sectors" in panel.unreadable_label.text()

    def test_a_clean_read_says_nothing_was_unreadable(self, app, tmp_path) -> None:
        detector = OpticalMediaDetector(
            sys_block=tmp_path / "sys", dev_root=tmp_path / "dev"
        )
        panel = OpticalPanel(detector=detector)

        from pam.ingestion.optical import OpticalExtractionReport

        report = OpticalExtractionReport(media=OpticalMedia(device_path="/dev/sr0"))
        panel.show_report(report)

        assert "Nothing was unreadable" in panel.unreadable_label.text()

    def test_an_imaged_disc_says_so(self, app, tmp_path) -> None:
        detector = OpticalMediaDetector(
            sys_block=tmp_path / "sys", dev_root=tmp_path / "dev"
        )
        panel = OpticalPanel(detector=detector)

        from pam.ingestion.optical import OpticalExtractionReport

        report = OpticalExtractionReport(media=OpticalMedia(device_path="/dev/sr0"))
        report.method = ExtractionMethod.IMAGE
        report.image_files = [Path("/tmp/rescued.jpg")]

        panel.show_report(report)

        assert "needed imaging" in panel.status.text()

    def test_the_recovered_files_are_available(self, app, tmp_path) -> None:
        detector = OpticalMediaDetector(
            sys_block=tmp_path / "sys", dev_root=tmp_path / "dev"
        )
        panel = OpticalPanel(detector=detector)

        from pam.ingestion.optical import OpticalExtractionReport

        report = OpticalExtractionReport(media=OpticalMedia(device_path="/dev/sr0"))
        report.image_files = [Path("/tmp/rescued.jpg")]
        panel.show_report(report)

        assert panel.recovered_files() == [Path("/tmp/rescued.jpg")]

    def test_the_panel_is_in_the_ingestion_section(self, app, db, tmp_path) -> None:
        from pam.ui.ingestion.panel import IngestionPanel

        panel = IngestionPanel(database=db)

        assert panel.tabs.count() == 2
        assert panel.tabs.tabText(1) == "Optical disc"
