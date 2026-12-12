"""Disk imaging with ``ddrescue``.

Optical discs are read-only media that are often *old*: the plastic
scratches, the dye fades, and the drive itself is a mechanical part
that is reaching the end of its life. A plain ``dd`` will read a disc
until it hits the first bad sector and then stop, which means one
scratch costs the whole disc. ``ddrescue`` does not: it reads the good
sectors first and comes back for the bad ones, so most of the disc is
recovered even when a chunk of it is unreadable.

That is why the imaging fallback exists at all. Direct extraction —
copying the files the filesystem offers — is fast and lossless when the
disc is healthy, and it is tried first. Imaging is the expensive
fallback for a disc that is not healthy.

The module wraps the tool rather than reimplementing it, and it never
installs anything: if ``ddrescue`` is not on the machine, the result
says so instead of pretending.
"""

from __future__ import annotations

import enum
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

logger = logging.getLogger(__name__)

#: The program used for imaging. On Mint this comes from the ``ddrescue``
#: package; PAM never installs it by itself.
EXECUTABLE = "ddrescue"

#: How many times the bad sectors are retried.
DEFAULT_RETRIES = 3


class ImagingStatus(str, enum.Enum):
    """What happened during an imaging run."""

    #: The whole disc was read.
    CREATED = "created"

    #: Some of the disc was unreadable, but the image is usable.
    PARTIAL = "partial"

    #: ``ddrescue`` is not installed.
    UNAVAILABLE = "unavailable"

    #: The imaging failed outright.
    FAILED = "failed"


@dataclass(frozen=True)
class ImagingResult:
    """The outcome of one imaging run."""

    status: ImagingStatus
    image_path: Path | None = None
    #: How many bytes the disc holds, when that could be worked out.
    bytes_total: int = 0
    #: How many bytes were actually read.
    bytes_recovered: int = 0
    #: How many bytes came back without an error.
    good_bytes: int = 0
    #: How many sectors could not be read.
    bad_sectors: int = 0
    #: The recovery log ``ddrescue`` wrote, if one was asked for.
    log_path: Path | None = None
    errors: tuple[str, ...] = ()
    detail: str = ""

    @property
    def is_usable(self) -> bool:
        """True when there is an image worth extracting files from.

        A partial image is usable: the unreadable parts are missing, but
        everything else was recovered, and the report says how much.
        """
        return (
            self.status in (ImagingStatus.CREATED, ImagingStatus.PARTIAL)
            and self.image_path is not None
            and self.image_path.exists()
        )

    @property
    def is_complete(self) -> bool:
        """True when the whole disc was read."""
        return self.status is ImagingStatus.CREATED

    @property
    def success_ratio(self) -> float:
        """The share of the disc that was recovered, from 0 to 1."""
        if self.bytes_total <= 0:
            return 0.0
        return min(1.0, self.bytes_recovered / self.bytes_total)

    def describe(self) -> str:
        """A sentence the user can read."""
        if self.status is ImagingStatus.UNAVAILABLE:
            return (
                "ddrescue is not installed, so the disc could not be imaged. "
                "Install the ddrescue package to use this fallback."
            )
        if self.status is ImagingStatus.FAILED:
            return self.detail or "The imaging failed."

        parts = [f"{_human_size(self.bytes_recovered)} recovered"]
        if self.bytes_total:
            parts[0] += f" of {_human_size(self.bytes_total)}"
        if self.bad_sectors:
            parts.append(f"{self.bad_sectors} unreadable sector(s)")
        else:
            parts.append("no unreadable sectors")
        return ", ".join(parts) + "."


@dataclass(frozen=True)
class CommandResult:
    """The result of running one external command."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandRunner(Protocol):
    """Runs external commands.

    The protocol exists so the tests can drive the imaging code without
    a disc and without the tool installed.
    """

    def run(
        self,
        command: list[str],
        timeout: int | None = None,
    ) -> CommandResult:
        ...

    def run_streaming(
        self,
        command: list[str],
        timeout: int | None = None,
        on_line: Callable[[str], None] | None = None,
    ) -> CommandResult:
        ...


class SubprocessRunner:
    """Runs commands for real."""

    def run(self, command: list[str], timeout: int | None = None) -> CommandResult:
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return CommandResult(returncode=1, stderr=str(exc))
        return CommandResult(
            returncode=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
        )

    def run_streaming(
        self,
        command: list[str],
        timeout: int | None = None,
        on_line: Callable[[str], None] | None = None,
    ) -> CommandResult:
        lines: list[str] = []
        errors: list[str] = []
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except OSError as exc:
            return CommandResult(returncode=1, stderr=str(exc))

        try:
            assert process.stdout is not None
            for line in process.stdout:
                lines.append(line)
                if on_line is not None:
                    on_line(line.rstrip("\n"))
            _, stderr = process.communicate(timeout=timeout)
        except subprocess.SubprocessError:
            process.kill()
            return CommandResult(returncode=1, stderr="The imaging timed out.")
        finally:
            if process.stdout is not None:
                process.stdout.close()

        if stderr:
            errors.append(stderr)
        return CommandResult(
            returncode=process.returncode if process.returncode is not None else 1,
            stdout="".join(lines),
            stderr="".join(errors),
        )


#: The progress ddrescue reports on one line, e.g.
#: ``   2048kB copied at 1024kB/s, 2048kB/2048kB (100%)``.
_PROGRESS_RE = re.compile(
    r"(?P<copied>[\d.]+)\s*(?P<copied_unit>[kMG]?B)\s+copied\s+at\s+.*?,\s*"
    r"(?P<read>[\d.]+)\s*(?P<read_unit>[kMG]?B)/"
    r"(?P<total>[\d.]+)\s*(?P<total_unit>[kMG]?B)\s*\(\s*(?P<percent>\d+)%\)"
)

#: The summary line that says how many sectors could not be read.
_BAD_SECTORS_RE = re.compile(r"(?P<count>\d+)\s+bad blocks?")

#: The final summary, e.g. ``2048kB copied, 0 errors``.
_FINAL_RE = re.compile(
    r"(?P<copied>[\d.]+)\s*(?P<unit>[kMG]?B)\s+copied,\s*(?P<errors>\d+)\s+errors?"
)

#: How many bytes one unit stands for.
_UNIT_BYTES = {
    "B": 1,
    "kB": 1024,
    "MB": 1024**2,
    "GB": 1024**3,
}


def parse_progress(line: str) -> tuple[int, int, int] | None:
    """Read one line of ddrescue output.

    Returns ``(copied_bytes, total_bytes, percent)``, or None when the
    line says nothing about progress.
    """
    match = _PROGRESS_RE.search(line)
    if match is None:
        return None

    copied = _to_bytes(match.group("copied"), match.group("copied_unit"))
    total = _to_bytes(match.group("total"), match.group("total_unit"))
    percent = int(match.group("percent"))
    return copied, total, percent

def parse_bad_sectors(line: str) -> int | None:
    """Read the number of unreadable sectors from one output line."""
    match = _BAD_SECTORS_RE.search(line)
    if match is None:
        return None
    return int(match.group("count"))


def parse_final_summary(line: str) -> tuple[int, int] | None:
    """Read the final summary: ``(copied_bytes, error_count)``."""
    match = _FINAL_RE.search(line)
    if match is None:
        return None
    copied = _to_bytes(match.group("copied"), match.group("unit"))
    return copied, int(match.group("errors"))


def _to_bytes(value: str, unit: str) -> int:
    try:
        number = float(value)
    except ValueError:
        return 0
    return int(number * _UNIT_BYTES.get(unit, 1))


def _human_size(size: int) -> str:
    """A size in words."""
    if size <= 0:
        return "0 bytes"
    units = ("bytes", "KB", "MB", "GB", "TB")
    value = float(size)
    index = 0
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    if index == 0:
        return f"{int(value)} {units[0]}"
    return f"{value:.1f} {units[index]}"


class DdrescueImager:
    """Makes a disk image with ``ddrescue``."""

    def __init__(
        self,
        executable: str = EXECUTABLE,
        runner: CommandRunner | None = None,
        retries: int = DEFAULT_RETRIES,
    ):
        self.executable = executable
        self.runner = runner or SubprocessRunner()
        self.retries = retries

    # -- availability ----------------------------------------------------

    def is_available(self) -> bool:
        """True when the imaging tool can be found on this machine."""
        return shutil.which(self.executable) is not None

    def version(self) -> str | None:
        """The installed version, or None when it is not available."""
        if not self.is_available():
            return None
        result = self.runner.run([self.executable, "-V"], timeout=15)
        if result.returncode != 0:
            return None
        for line in result.stdout.splitlines():
            if line.strip():
                return line.strip()
        return None

    # -- imaging ---------------------------------------------------------

    def image(
        self,
        device: str | Path,
        output: str | Path,
        log: str | Path | None = None,
        on_progress: Callable[[int, int, int], None] | None = None,
        timeout: int | None = None,
    ) -> ImagingResult:
        """Image a device into a file.

        The progress callback is called with
        ``(copied_bytes, total_bytes, percent)`` as the read proceeds.
        """
        if not self.is_available():
            return ImagingResult(
                status=ImagingStatus.UNAVAILABLE,
                detail=(
                    f"{self.executable} is not installed, so the disc cannot be "
                    "imaged."
                ),
            )

        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        log_path = Path(log) if log else None
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)

        command = [
            self.executable,
            "-f",
            "-r",
            str(self.retries),
            str(device),
            str(target),
        ]
        if log_path is not None:
            command.append(str(log_path))

        copied = 0
        total = 0
        bad_sectors = 0
        errors: list[str] = []

        def handle(line: str) -> None:
            nonlocal copied, total, bad_sectors
            progress = parse_progress(line)
            if progress is not None:
                copied, total, percent = progress
                if on_progress is not None:
                    on_progress(copied, total, percent)
                return
            sectors = parse_bad_sectors(line)
            if sectors is not None:
                bad_sectors = max(bad_sectors, sectors)
                return
            summary = parse_final_summary(line)
            if summary is not None:
                copied = max(copied, summary[0])

        result = self.runner.run_streaming(command, timeout=timeout, on_line=handle)

        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            return ImagingResult(
                status=ImagingStatus.FAILED,
                image_path=target if target.exists() else None,
                bytes_total=total,
                bytes_recovered=copied,
                good_bytes=copied,
                bad_sectors=bad_sectors,
                log_path=log_path,
                errors=(detail,) if detail else (),
                detail=detail or "The imaging failed.",
            )

        if not target.exists():
            return ImagingResult(
                status=ImagingStatus.FAILED,
                bytes_total=total,
                bytes_recovered=copied,
                bad_sectors=bad_sectors,
                log_path=log_path,
                detail="The imaging produced no image file.",
            )

        image_size = target.stat().st_size
        recovered = copied or image_size
        total = total or image_size

        status = ImagingStatus.PARTIAL if bad_sectors else ImagingStatus.CREATED
        if bad_sectors:
            errors.append(
                f"{bad_sectors} sector(s) could not be read and were left blank."
            )

        return ImagingResult(
            status=status,
            image_path=target,
            bytes_total=total,
            bytes_recovered=recovered,
            good_bytes=recovered,
            bad_sectors=bad_sectors,
            log_path=log_path,
            errors=tuple(errors),
        )


@dataclass
class ImageExtractor:
    """Pulls files out of a disk image.

    The image is not a filesystem PAM can mount, so the files are taken
    out with an archiver that understands ISO 9660 and UDF. Several are
    tried in turn, because no single one is installed everywhere: Mint
    ships ``bsdtar``, and ``7z`` and ``xorriso`` are the usual
    alternatives.
    """

    extractors: list[tuple[str, list[str]]] = field(
        default_factory=lambda: [
            ("bsdtar", ["bsdtar", "-xf", "{image}", "-C", "{destination}"]),
            ("xorriso", ["xorriso", "-osirrox", "on", "-indev", "{image}",
                         "-extract", "/", "{destination}"]),
            ("7z", ["7z", "x", "-y", "-o{destination}", "{image}"]),
        ]
    )
    runner: CommandRunner = field(default_factory=SubprocessRunner)

    def extract(
        self,
        image: str | Path,
        destination: str | Path,
    ) -> tuple[list[Path], list[str]]:
        """Take the files out of an image.

        Returns the files that came out and the errors that happened.
        The first extractor that produces any files wins; the rest are
        not tried.
        """
        target = Path(destination)
        target.mkdir(parents=True, exist_ok=True)

        errors: list[str] = []
        for name, template in self.extractors:
            if shutil.which(template[0]) is None:
                errors.append(f"{name} is not installed")
                continue

            command = [
                part.format(image=str(image), destination=str(target))
                for part in template
            ]
            result = self.runner.run(command, timeout=600)
            found = _files_under(target)
            if found:
                return found, errors
            detail = (result.stderr or result.stdout or "").strip()
            errors.append(
                f"{name} could not read the image"
                + (f": {detail.splitlines()[-1]}" if detail else "")
            )

        return [], errors


def _files_under(root: Path) -> list[Path]:
    """Every regular file under a folder, sorted."""
    found: list[Path] = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            found.append(path)
    return found
