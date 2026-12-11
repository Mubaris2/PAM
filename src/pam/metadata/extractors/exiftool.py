"""ExifTool wrapper for image metadata.

ExifTool is an external program. PAM never installs it; it is only used when
it is already present on the system.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path

from pam.media.models import MediaType
from pam.metadata.models import (
    ExtractorInfo,
    ExtractorStatus,
    ExtractionResult,
    FieldValue,
)

logger = logging.getLogger(__name__)

EXECUTABLE = "exiftool"

#: ExifTool tag groups PAM cares about.
DEFAULT_GROUPS = ("EXIF", "IPTC", "XMP", "File", "Composite")

#: Tags that are noise for an archive and are never stored.
IGNORED_TAGS = frozenset({
    "SourceFile",
    "Directory",
    "FileName",
    "FilePermissions",
    "FileTypeExtension",
    "MIMEType",
    "ExifToolVersion",
    "Warning",
    "Error",
})


class ExifToolError(Exception):
    """Raised when ExifTool cannot be run or returns unusable output."""


class ExifToolExtractor:
    """Extracts EXIF, IPTC and XMP metadata from images."""

    name = "exiftool"
    executable = EXECUTABLE
    enabled = True
    description = "EXIF, IPTC and XMP metadata from images (ExifTool)"
    media_types = (MediaType.IMAGE,)

    def __init__(
        self,
        executable: str = EXECUTABLE,
        groups: tuple[str, ...] = DEFAULT_GROUPS,
        timeout: int = 120,
    ):
        self.executable = executable
        self.groups = groups
        self.timeout = timeout

    # -- availability ----------------------------------------------------

    def is_available(self) -> bool:
        """True when the ExifTool program can be found on this system."""
        return shutil.which(self.executable) is not None

    def version(self) -> str | None:
        """The installed ExifTool version, or None when it is not available."""
        if not self.is_available():
            return None
        try:
            completed = subprocess.run(
                [self.executable, "-ver"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            return None
        return completed.stdout.strip() or None

    def info(self) -> ExtractorInfo:
        """Describe this extractor and whether it can be used."""
        available = self.is_available()
        return ExtractorInfo(
            name=self.name,
            executable=self.executable,
            description=self.description,
            media_types=self.media_types,
            available=available,
            version=self.version() if available else None,
            detail=None if available else f"{self.executable} was not found on PATH",
        )

    # -- extraction ------------------------------------------------------

    def extract(self, path: str | Path) -> ExtractionResult:
        """Extract image metadata from one file."""
        file_path = Path(path)

        if not self.is_available():
            return ExtractionResult(
                path=str(file_path),
                extractor=self.name,
                status=ExtractorStatus.UNAVAILABLE,
                media_type=MediaType.IMAGE,
                detail=f"{self.executable} is not installed or not on PATH",
            )

        if not file_path.exists():
            return ExtractionResult(
                path=str(file_path),
                extractor=self.name,
                status=ExtractorStatus.FAILED,
                media_type=MediaType.IMAGE,
                detail=f"File does not exist: {file_path}",
            )

        try:
            payload = self._run(file_path)
        except ExifToolError as exc:
            return ExtractionResult(
                path=str(file_path),
                extractor=self.name,
                status=ExtractorStatus.FAILED,
                media_type=MediaType.IMAGE,
                detail=str(exc),
            )

        fields = self._to_fields(payload)
        return ExtractionResult(
            path=str(file_path),
            extractor=self.name,
            status=ExtractorStatus.OK,
            media_type=MediaType.IMAGE,
            fields=fields,
        )

    def _run(self, file_path: Path) -> dict[str, object]:
        """Run ExifTool with JSON output and parse the result."""
        command = [self.executable, "-json", "-G1", "-n"]
        for group in self.groups:
            command.extend(["-", group])
        command.append(str(file_path))

        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExifToolError(
                f"ExifTool timed out after {self.timeout}s on {file_path.name}"
            ) from exc
        except OSError as exc:
            raise ExifToolError(f"Could not run ExifTool: {exc}") from exc

        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise ExifToolError(f"ExifTool failed on {file_path.name}: {detail}")

        try:
            data = json.loads(completed.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise ExifToolError(f"Could not parse ExifTool output: {exc}") from exc

        if not isinstance(data, list) or not data:
            raise ExifToolError(f"ExifTool returned no data for {file_path.name}")

        first = data[0]
        if not isinstance(first, dict):
            raise ExifToolError(f"ExifTool returned unexpected data for {file_path.name}")
        return first

    @staticmethod
    def _to_fields(payload: dict[str, object]) -> list[FieldValue]:
        """Turn ExifTool's grouped keys into flat field values."""
        fields: list[FieldValue] = []
        for key, value in payload.items():
            if key in IGNORED_TAGS:
                continue
            if value is None:
                continue
            if isinstance(value, dict):
                # A structured value (ExifTool's "structured" output) is
                # flattened to its leaf keys so nothing becomes a Python
                # repr in the database.
                for leaf_key, leaf_value in value.items():
                    if leaf_value is None:
                        continue
                    name = f"{key}:{leaf_key}"
                    fields.append(
                        FieldValue.from_raw(name, leaf_value, extractor="exiftool")
                    )
                continue
            if isinstance(value, (list, tuple)):
                parts = [str(v) for v in value if v is not None]
                if not parts:
                    continue
                value = ", ".join(parts)
            name = str(key).strip()
            if not name:
                continue
            fields.append(FieldValue.from_raw(name, value, extractor="exiftool"))
        return fields
