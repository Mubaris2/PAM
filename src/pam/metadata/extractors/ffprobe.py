"""FFprobe wrapper for video metadata.

FFprobe ships with FFmpeg. PAM never installs it; it is only used when it is
already present on the system.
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

EXECUTABLE = "ffprobe"


class FFprobeError(Exception):
    """Raised when FFprobe cannot be run or returns unusable output."""


class FFprobeExtractor:
    """Extracts duration, codec, resolution and creation time from videos."""

    name = "ffprobe"
    executable = EXECUTABLE
    enabled = True
    description = "Duration, codec, resolution and creation time from videos (FFprobe)"
    media_types = (MediaType.VIDEO,)

    def __init__(self, executable: str = EXECUTABLE, timeout: int = 120):
        self.executable = executable
        self.timeout = timeout

    # -- availability ----------------------------------------------------

    def is_available(self) -> bool:
        """True when the FFprobe program can be found on this system."""
        return shutil.which(self.executable) is not None

    def version(self) -> str | None:
        """The installed FFmpeg version, or None when it is not available."""
        if not self.is_available():
            return None
        try:
            completed = subprocess.run(
                [self.executable, "-version"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            return None
        first = completed.stdout.splitlines()[0] if completed.stdout else ""
        return first.strip() or None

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
        """Extract video metadata from one file."""
        file_path = Path(path)

        if not self.is_available():
            return ExtractionResult(
                path=str(file_path),
                extractor=self.name,
                status=ExtractorStatus.UNAVAILABLE,
                media_type=MediaType.VIDEO,
                detail=f"{self.executable} is not installed or not on PATH",
            )

        if not file_path.exists():
            return ExtractionResult(
                path=str(file_path),
                extractor=self.name,
                status=ExtractorStatus.FAILED,
                media_type=MediaType.VIDEO,
                detail=f"File does not exist: {file_path}",
            )

        try:
            payload = self._run(file_path)
        except FFprobeError as exc:
            return ExtractionResult(
                path=str(file_path),
                extractor=self.name,
                status=ExtractorStatus.FAILED,
                media_type=MediaType.VIDEO,
                detail=str(exc),
            )

        fields = self._to_fields(payload)
        return ExtractionResult(
            path=str(file_path),
            extractor=self.name,
            status=ExtractorStatus.OK,
            media_type=MediaType.VIDEO,
            fields=fields,
        )

    def _run(self, file_path: Path) -> dict[str, object]:
        """Run FFprobe with JSON output and parse the result."""
        command = [
            self.executable,
            "-v", "quiet",
            "-print_format", "json",
            "-show_format",
            "-show_streams",
            str(file_path),
        ]

        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise FFprobeError(
                f"FFprobe timed out after {self.timeout}s on {file_path.name}"
            ) from exc
        except OSError as exc:
            raise FFprobeError(f"Could not run FFprobe: {exc}") from exc

        if completed.returncode != 0:
            detail = (completed.stderr or "").strip()
            raise FFprobeError(f"FFprobe failed on {file_path.name}: {detail}")

        try:
            data = json.loads(completed.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise FFprobeError(f"Could not parse FFprobe output: {exc}") from exc

        if not isinstance(data, dict):
            raise FFprobeError(f"FFprobe returned unexpected data for {file_path.name}")
        return data

    @staticmethod
    def _to_fields(payload: dict[str, object]) -> list[FieldValue]:
        """Turn FFprobe's format and stream sections into flat fields."""
        fields: list[FieldValue] = []

        fmt = payload.get("format")
        if isinstance(fmt, dict):
            for key, value in fmt.items():
                if value is None or key == "tags":
                    continue
                name = f"format:{key}"
                if key == "duration":
                    name = "duration_seconds"
                elif key == "creation_time":
                    name = "creation_time"
                fields.append(FieldValue.from_raw(name, value, extractor="ffprobe"))

        tags = fmt.get("tags")
        if isinstance(tags, dict):
            for key, value in tags.items():
                if value is None:
                    continue
                fields.append(
                    FieldValue.from_raw(f"format:{key}", value, extractor="ffprobe")
                )

        streams = payload.get("streams")
        if isinstance(streams, list):
            for index, stream in enumerate(streams):
                if not isinstance(stream, dict):
                    continue
                codec_type = stream.get("codec_type", "stream")
                for key, value in stream.items():
                    if value is None or key == "tags":
                        continue
                    if isinstance(value, dict):
                        # Disposition and similar structures are flattened
                        # rather than stored as a Python repr.
                        for leaf_key, leaf_value in value.items():
                            if leaf_value is None:
                                continue
                            fields.append(
                                FieldValue.from_raw(
                                    f"{codec_type}:{key}:{leaf_key}",
                                    leaf_value,
                                    extractor="ffprobe",
                                )
                            )
                        continue
                    name = f"{codec_type}:{key}"
                    if key == "width":
                        name = "width"
                    elif key == "height":
                        name = "height"
                    elif key == "codec_name":
                        name = "codec"
                    elif key == "duration":
                        name = f"{codec_type}_duration_seconds"
                    fields.append(
                        FieldValue.from_raw(name, value, extractor="ffprobe")
                    )
                tags = stream.get("tags")
                if isinstance(tags, dict):
                    for key, value in tags.items():
                        if value is None:
                            continue
                        name = f"{codec_type}:{key}"
                        if key == "creation_time":
                            name = "creation_time"
                        fields.append(
                            FieldValue.from_raw(name, value, extractor="ffprobe")
                        )

        return fields
