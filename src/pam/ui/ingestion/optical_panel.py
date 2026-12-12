"""The optical media panel.

This panel is the screen for reading a CD or a DVD, and it is built
around one honest fact: **reading an old disc can go wrong, and the
user deserves to see exactly what happened.**

So the panel shows four things, and it never hides one behind another:

* **What was read directly** — the files copied off the disc.
* **What came from the image** — the files rescued from a ddrescue
  image after the direct read failed.
* **What could not be read** — the unreadable portions, in words.
* **The progress of the imaging** — while it runs.

The fallback is never silent. If PAM images a disc, the panel says so,
because a photo that needed rescuing is a photo the user should know
about.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pam.ingestion.imaging import ImagingResult, ImagingStatus
from pam.ingestion.optical import (
    ExtractionMethod,
    OpticalExtractionReport,
    OpticalIngestor,
    OpticalMedia,
    OpticalMediaDetector,
    OpticalMediaKind,
)

logger = logging.getLogger(__name__)


class _ImagingWorker(QThread):
    """Runs the imaging in the background so the window stays alive."""

    progress = Signal(int, int, int)
    finished = Signal(object)

    def __init__(self, ingestor: OpticalIngestor, media: OpticalMedia, destination: Path):
        super().__init__()
        self.ingestor = ingestor
        self.media = media
        self.destination = destination

    def run(self) -> None:  # noqa: D102 - Qt entry point
        result = self.ingestor.image(
            self.media,
            self.destination,
            on_progress=lambda copied, total, percent: self.progress.emit(
                copied, total, percent
            ),
        )
        self.finished.emit(result)


class OpticalPanel(QWidget):
    """The optical media panel."""

    #: Emitted with the report when a disc has been read.
    extractionFinished = Signal(object)

    def __init__(
        self,
        detector: OpticalMediaDetector | None = None,
        ingestor: OpticalIngestor | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.detector = detector or OpticalMediaDetector()
        self.ingestor = ingestor or OpticalIngestor()
        self._worker: _ImagingWorker | None = None
        self._report: OpticalExtractionReport | None = None

        self._build()
        self.refresh()

    def _build(self) -> None:
        self.disc_combo = QComboBox()
        self.disc_combo.setObjectName("optical-disc")
        self.disc_combo.setMinimumWidth(240)

        self.refresh_button = QPushButton("Rescan")
        self.refresh_button.setObjectName("rescan-discs")
        self.refresh_button.clicked.connect(self.refresh)

        self.force_imaging = QCheckBox("Always image the disc")
        self.force_imaging.setObjectName("force-imaging")
        self.force_imaging.setToolTip(
            "Skip the direct read and make an image straight away. "
            "Slower, but it recovers more from a damaged disc."
        )

        self.read_button = QPushButton("Read the disc")
        self.read_button.setObjectName("read-disc")
        self.read_button.clicked.connect(self.read_disc)
        self.read_button.setEnabled(False)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("imaging-progress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setVisible(False)

        self.status = QLabel("No optical media found.")
        self.status.setObjectName("optical-status")
        self.status.setWordWrap(True)

        self.direct_list = QListWidget()
        self.direct_list.setObjectName("direct-files")

        self.image_list = QListWidget()
        self.image_list.setObjectName("image-files")

        self.unreadable_label = QLabel("")
        self.unreadable_label.setObjectName("unreadable")
        self.unreadable_label.setWordWrap(True)

        direct_group = QGroupBox("Read directly from the disc")
        direct_layout = QVBoxLayout(direct_group)
        direct_layout.addWidget(self.direct_list)

        image_group = QGroupBox("Recovered from the image")
        image_layout = QVBoxLayout(image_group)
        image_layout.addWidget(self.image_list)

        problems_group = QGroupBox("What could not be read")
        problems_layout = QVBoxLayout(problems_group)
        problems_layout.addWidget(self.unreadable_label)

        disc_row = QHBoxLayout()
        disc_row.addWidget(QLabel("Disc:"))
        disc_row.addWidget(self.disc_combo, 1)
        disc_row.addWidget(self.refresh_button)

        buttons = QHBoxLayout()
        buttons.addWidget(self.force_imaging)
        buttons.addStretch(1)
        buttons.addWidget(self.read_button)

        layout = QVBoxLayout(self)
        layout.addLayout(disc_row)
        layout.addLayout(buttons)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status)
        layout.addWidget(direct_group, 1)
        layout.addWidget(image_group, 1)
        layout.addWidget(problems_group)
        self.setObjectName("optical-panel")

    # -- detection -------------------------------------------------------

    def refresh(self) -> list[OpticalMedia]:
        """Look for optical media again."""
        self.disc_combo.clear()
        try:
            found = self.detector.detect()
        except Exception:  # noqa: BLE001 - a broken sysfs must not crash the UI
            logger.exception("Could not look for optical media")
            found = []

        for media in found:
            self.disc_combo.addItem(self._label_for(media), media)
        self.read_button.setEnabled(bool(found))

        if not found:
            self.status.setText(
                "No optical media found. Insert a CD or DVD and press Rescan."
            )
        else:
            self.status.setText(f"{len(found)} optical medium(s) found.")
        return found

    @staticmethod
    def _label_for(media: OpticalMedia) -> str:
        """How a disc is listed."""
        kind = {
            OpticalMediaKind.CD: "CD",
            OpticalMediaKind.DVD: "DVD",
            OpticalMediaKind.BD: "Blu-ray",
            OpticalMediaKind.UNKNOWN: "Optical",
        }[media.kind]
        mounted = "mounted" if media.is_mounted else "not mounted"
        return f"{kind}: {media.name} ({mounted})"

    def current_media(self) -> OpticalMedia | None:
        """The disc the user has chosen."""
        return self.disc_combo.currentData()

    # -- reading ---------------------------------------------------------

    def read_disc(self) -> None:
        """Read the chosen disc.

        A disc that is mounted and healthy is read directly, which is
        fast. Anything else is imaged, and the progress is shown while
        it runs.
        """
        media = self.current_media()
        if media is None:
            return

        destination = Path.home() / ".local" / "share" / "pam" / "optical"
        destination.mkdir(parents=True, exist_ok=True)

        if self.force_imaging.isChecked() or not media.is_mounted:
            self._start_imaging(media, destination)
            return

        self.status.setText(f"Reading {media.name}…")
        report = self.ingestor.ingest(
            media, destination, force_imaging=False
        )
        self.show_report(report)

    def _start_imaging(self, media: OpticalMedia, destination: Path) -> None:
        """Image the disc in the background."""
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.read_button.setEnabled(False)
        self.status.setText(f"Imaging {media.name}…")

        self._worker = _ImagingWorker(self.ingestor, media, destination)
        self._worker.progress.connect(self._on_progress)
        self._worker.finished.connect(self._on_imaging_finished)
        self._worker.start()

    def _on_progress(self, copied: int, total: int, percent: int) -> None:
        """The imaging is under way."""
        self.progress_bar.setValue(percent)
        self.status.setText(
            f"Imaging… {copied} of {total} bytes read ({percent}%)."
        )

    def _on_imaging_finished(self, result: ImagingResult) -> None:
        """The imaging has finished."""
        self.progress_bar.setVisible(False)
        self.read_button.setEnabled(self.disc_combo.count() > 0)
        self.status.setText(result.describe())
        if result.status is ImagingStatus.UNAVAILABLE:
            self.unreadable_label.setText(result.detail)

    # -- reporting -------------------------------------------------------

    def show_report(self, report: OpticalExtractionReport) -> None:
        """Show what came out of a disc."""
        self._report = report

        self.direct_list.clear()
        for path in report.direct_files:
            self.direct_list.addItem(QListWidgetItem(path.name))

        self.image_list.clear()
        for path in report.image_files:
            self.image_list.addItem(QListWidgetItem(path.name))

        if report.unreadable:
            self.unreadable_label.setText("\n".join(report.unreadable))
        elif report.errors:
            self.unreadable_label.setText("\n".join(report.errors))
        else:
            self.unreadable_label.setText("Nothing was unreadable.")

        if report.method is ExtractionMethod.IMAGE:
            self.status.setText(
                f"{report.describe()} The disc needed imaging, so these files "
                "were rescued rather than copied."
            )
        else:
            self.status.setText(report.describe())

        self.extractionFinished.emit(report)

    def report(self) -> OpticalExtractionReport | None:
        """The last report."""
        return self._report

    def recovered_files(self) -> list[Path]:
        """Every file that was recovered, direct ones first."""
        if self._report is None:
            return []
        return self._report.files
