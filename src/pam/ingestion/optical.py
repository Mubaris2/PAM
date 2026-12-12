"""Optical media: detection, direct extraction, and the imaging fallback.

An optical disc is the one medium where *reading the files* and *saving
the disc* are genuinely different operations, and where the second one
can succeed when the first one fails.

The workflow is deliberately ordered from cheap to expensive:

1. **Direct extraction.** The disc is mounted (or already mounted) and
   its files are copied. Fast, lossless, and the right choice for a
   healthy disc.
2. **Imaging fallback.** If the direct read fails, is unreliable, or
   produces errors, the disc is imaged with ``ddrescue`` and the files
   are taken out of the image instead. Slower and it produces a large
   file, but it recovers most of a damaged disc.

The distinction between the two is preserved all the way through: the
report says which files came from a direct read and which came out of
an image, and how much of the disc could not be read at all. A user
looking at a photo from a rescued disc deserves to know it was rescued.
"""

from __future__ import annotations

import enum
import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pam.ingestion.imaging import (
    DdrescueImager,
    ImageExtractor,
    ImagingResult,
    ImagingStatus,
)
from pam.ingestion.models import DiscoveredFile, classify_file
from pam.media.models import MediaType

logger = logging.getLogger(__name__)


class OpticalMediaKind(str, enum.Enum):
    """What kind of optical medium was found."""

    CD = "cd"
    DVD = "dvd"
    BD = "bd"
    UNKNOWN = "unknown"


class ExtractionMethod(str, enum.Enum):
    """How the files were obtained."""

    #: Copied straight off the disc.
    DIRECT = "direct"

    #: Taken out of an image made from the disc.
    IMAGE = "image"

    #: Nothing was obtained.
    NONE = "none"


@dataclass(frozen=True)
class OpticalMedia:
    """One optical medium that was found."""

    device_path: str
    mount_path: str | None = None
    label: str | None = None
    kind: OpticalMediaKind = OpticalMediaKind.UNKNOWN

    @property
    def name(self) -> str:
        """A name the user can recognise."""
        if self.label:
            return self.label
        return Path(self.device_path).name or self.device_path

    @property
    def is_mounted(self) -> bool:
        return self.mount_path is not None and Path(self.mount_path).exists()


@dataclass
class DirectExtractionResult:
    """What came out of reading the disc directly."""

    files: list[Path] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: True when the read looks trustworthy. A read with errors is not.
    is_reliable: bool = True

    @property
    def succeeded(self) -> bool:
        return bool(self.files) and self.is_reliable


@dataclass
class OpticalExtractionReport:
    """The whole story of one optical ingestion."""

    media: OpticalMedia
    method: ExtractionMethod = ExtractionMethod.NONE
    #: Files that came off the disc directly.
    direct_files: list[Path] = field(default_factory=list)
    #: Files that came out of an image.
    image_files: list[Path] = field(default_factory=list)
    #: The image, when one was made.
    image: ImagingResult | None = None
    errors: list[str] = field(default_factory=list)
    #: The parts of the disc that could not be read.
    unreadable: list[str] = field(default_factory=list)

    @property
    def files(self) -> list[Path]:
        """Every recovered file, direct ones first."""
        return list(self.direct_files) + list(self.image_files)

    @property
    def recovered_count(self) -> int:
        return len(self.files)

    @property
    def has_failures(self) -> bool:
        """True when something did not work out."""
        return bool(self.errors) or bool(self.unreadable)

    def describe(self) -> str:
        """A sentence the user can read."""
        if self.method is ExtractionMethod.DIRECT:
            text = f"{len(self.direct_files)} file(s) read directly from the disc."
        elif self.method is ExtractionMethod.IMAGE:
            text = (
                f"{len(self.image_files)} file(s) recovered from an image of the disc."
            )
        else:
            text = "Nothing could be read from the disc."

        if self.unreadable:
            text += f" {len(self.unreadable)} portion(s) were unreadable."
        return text


class OpticalMediaDetector:
    """Finds optical media on the system.

    Detection reads the block devices, not the filesystems: an optical
    drive shows up in ``/sys/block`` with a type of ``rom``, and its
    ``/dev/srN`` node is what an image has to be made from.
    """

    #: Where the kernel describes the block devices.
    SYS_BLOCK = Path("/sys/block")

    def __init__(self, sys_block: Path | None = None, dev_root: Path | None = None):
        self.sys_block = sys_block or self.SYS_BLOCK
        self.dev_root = dev_root or Path("/dev")

    def detect(self) -> list[OpticalMedia]:
        """Every optical medium the system knows about."""
        found: list[OpticalMedia] = []

        for entry in sorted(self.sys_block.glob("*")):
            if not (entry / "device").exists() and entry.name.startswith("sr"):
                # An sr device without its own device directory is a
                # partition-like view; the parent drive is handled below.
                continue
            kind = self._kind_of(entry)
            if kind is None:
                continue

            device = self._device_for(entry)
            if device is None:
                continue

            found.append(
                OpticalMedia(
                    device_path=str(device),
                    mount_path=self._mounted_at(device),
                    label=self._label_of(entry),
                    kind=kind,
                )
            )

        return found

    @staticmethod
    def _kind_of(entry: Path) -> OpticalMediaKind | None:
        """The kind of optical drive a sysfs entry is, or None."""
        removable = _read(entry / "removable")
        if removable != "1":
            return None

        # sr0 is a CD/DVD drive; bd0 is a Blu-ray drive.
        name = entry.name
        if name.startswith("sr"):
            return OpticalMediaKind.CD
        if name.startswith("bd"):
            return OpticalMediaKind.BD
        return OpticalMediaKind.UNKNOWN

    def _device_for(self, entry: Path) -> Path | None:
        """The device node for a drive."""
        name = entry.name
        candidate = self.dev_root / name
        if candidate.exists():
            return candidate
        return None

    def _mounted_at(self, device: Path) -> str | None:
        """Where a device is mounted, read from the mount table."""
        try:
            with open("/proc/self/mountinfo", encoding="utf-8") as handle:
                lines = handle.readlines()
        except OSError:
            return None

        for line in lines:
            fields = line.split(" - ")
            if len(fields) < 2:
                continue
            source = fields[1].split()[1] if len(fields[1].split()) > 1 else ""
            if source != str(device):
                continue
            mount_point = fields[0].split()[4]
            return mount_point.replace("\\040", " ")
        return None

    @staticmethod
    def _label_of(entry: Path) -> str | None:
        """The medium's label, when the drive reports one."""
        for name in ("label", "device/label"):
            value = _read(entry / name)
            if value:
                return value
        return None


def _read(path: Path) -> str | None:
    """Read a sysfs file, returning None when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


class OpticalIngestor:
    """Reads an optical disc, directly first and by imaging if needed.

    The two steps are separate methods with separate results, so the
    decision to image is explicit and visible rather than hidden inside
    one long function.
    """

    def __init__(
        self,
        imager: DdrescueImager | None = None,
        extractor: ImageExtractor | None = None,
        runner=None,
    ):
        self.imager = imager or DdrescueImager()
        self.extractor = extractor or ImageExtractor()
        self.runner = runner

    # -- direct ----------------------------------------------------------

    def extract_direct(
        self,
        media: OpticalMedia,
        destination: str | Path,
    ) -> DirectExtractionResult:
        """Copy the files off the disc, if it is mounted.

        A disc that is not mounted cannot be read directly, and a read
        that reports errors is not trustworthy — that is what triggers
        the imaging fallback.
        """
        target = Path(destination)
        target.mkdir(parents=True, exist_ok=True)

        if not media.is_mounted:
            return DirectExtractionResult(
                errors=["The disc is not mounted, so it could not be read directly."],
                is_reliable=False,
            )

        files: list[Path] = []
        errors: list[str] = []
        source_root = Path(media.mount_path or "")

        for path in sorted(source_root.rglob("*")):
            if not path.is_file():
                continue
            try:
                copied = target / path.relative_to(source_root)
                copied.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, copied)
            except OSError as exc:
                errors.append(f"{path.name}: {exc}")
                continue
            files.append(copied)

        if not files:
            errors.append("The disc holds no readable files.")

        return DirectExtractionResult(
            files=files,
            errors=errors,
            is_reliable=not errors,
        )

    # -- imaging ---------------------------------------------------------

    def image(
        self,
        media: OpticalMedia,
        destination: str | Path,
        on_progress: Callable[[int, int, int], None] | None = None,
        timeout: int | None = None,
    ) -> ImagingResult:
        """Image the disc, so the unreadable parts can be recovered."""
        target = Path(destination)
        target.mkdir(parents=True, exist_ok=True)
        return self.imager.image(
            media.device_path,
            target / "disc.img",
            log=target / "ddrescue.log",
            on_progress=on_progress,
            timeout=timeout,
        )

    # -- the whole thing -------------------------------------------------

    def ingest(
        self,
        media: OpticalMedia,
        destination: str | Path,
        force_imaging: bool = False,
        on_progress: Callable[[int, int, int], None] | None = None,
        timeout: int | None = None,
    ) -> OpticalExtractionReport:
        """Read a disc, falling back to imaging when the direct read fails.

        The report says which method was used, which files came from
        where, and what could not be recovered.
        """
        target = Path(destination)
        target.mkdir(parents=True, exist_ok=True)
        report = OpticalExtractionReport(media=media)

        if not force_imaging:
            direct = self.extract_direct(media, target / "direct")
            report.direct_files = direct.files
            report.errors.extend(direct.errors)

            if direct.succeeded:
                report.method = ExtractionMethod.DIRECT
                return report

            logger.info(
                "The direct read of %s was not reliable; imaging instead",
                media.name,
            )

        # The fallback.
        image_result = self.image(
            media, target / "image", on_progress=on_progress, timeout=timeout
        )
        report.image = image_result
        report.errors.extend(image_result.errors)

        if image_result.status is ImagingStatus.UNAVAILABLE:
            report.method = ExtractionMethod.NONE
            report.errors.append(image_result.detail)
            return report

        if not image_result.is_usable:
            report.method = ExtractionMethod.NONE
            report.errors.append(image_result.detail or "The imaging failed.")
            return report

        extracted, errors = self.extractor.extract(
            image_result.image_path, target / "image" / "files"
        )
        report.image_files = extracted
        report.errors.extend(errors)

        if extracted:
            report.method = ExtractionMethod.IMAGE
        else:
            report.method = ExtractionMethod.NONE
            report.errors.append(
                "The image was made, but no files could be taken out of it."
            )

        if image_result.bad_sectors:
            report.unreadable.append(
                f"{image_result.bad_sectors} sector(s) of {media.name} "
                "could not be read."
            )

        return report


def discovered_from(files: list[Path]) -> list[DiscoveredFile]:
    """Turn recovered files into discovery records.

    Files that PAM does not handle are left out: an optical disc holds
    more than photographs, and the archive has no use for the rest.
    """
    found: list[DiscoveredFile] = []
    for path in files:
        media_type = classify_file(path)
        if media_type is MediaType.UNSUPPORTED:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = None
        found.append(
            DiscoveredFile(path=str(path), size_bytes=size, media_type=media_type)
        )
    return found
