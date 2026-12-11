"""Value objects for metadata extraction."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from pam.media.models import MediaType


class ExtractorStatus(str, Enum):
    """What happened when an extractor was used."""

    OK = "ok"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    SKIPPED = "skipped"


#: Value types understood by the ``media_metadata`` table.
VALUE_TEXT = "text"
VALUE_NUMBER = "number"
VALUE_DATETIME = "datetime"


#: Key fragments that mark a field as a moment in time. "time" alone is not
#: enough: "start_time" and "time_base" are numeric, not timestamps.
_DATE_HINTS = (
    "date",
    "datetime",
    "creationtime",
    "createdate",
    "modifydate",
)

_NUMERIC_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")

#: exiftool/ffprobe keys whose value is a moment in time.
_DATE_KEYS = frozenset({
    "exif:datetimeoriginal",
    "exif:datetime",
    "exif:datetime digitized",
    "exif:createdate",
    "exif:modifydate",
    "file:filemodifydate",
    "file:fileaccessdate",
    "file:fileinodechangedate",
    "file:filecreatedate",
    "xmp:createdate",
    "xmp:modifydate",
    "iptc:datetimearrival",
    "quicktime:createdate",
    "quicktime:modifydate",
    "creation_time",
    "creation_time_utc",
    "com.apple.quicktime.creationdate",
})

#: Whether a field is worth storing as a number rather than text.
_NUMERIC_KEYS = frozenset({
    "duration_seconds",
    "duration",
    "width",
    "height",
    "video_width",
    "video_height",
    "exif:imagewidth",
    "exif:imageheight",
    "exif:xresolution",
    "exif:yresolution",
    "exif:exifimagewidth",
    "exif:exifimageheight",
    "exif:iso",
    "exif:fnumber",
    "exif:focallength",
    "exif:exposuretime",
    "exif:shutterspeedvalue",
    "file:filesize",
    "format:size",
    "format:nb_streams",
    "format:bit_rate",
    "start_time",
    "video:start_time",
    "video:time_base",
    "video:duration_ts",
    "video_duration_seconds",
    "audio_duration_seconds",
    "video:nb_frames",
    "video:index",
    "video:coded_width",
    "video:coded_height",
})


def utc_now() -> str:
    """Current UTC time as an ISO-8601 string with a ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def normalise_datetime(raw: str) -> str | None:
    """Best-effort conversion of an extractor timestamp to UTC ISO-8601.

    exiftool and ffprobe print many shapes (``2024:05:01 12:30:00``,
    ``2024-05-01T12:30:00Z``, ``2024-05-01 12:30:00+05:30``). Only a confident
    parse is converted; anything ambiguous is returned unchanged so no
    information is invented.
    """
    text = raw.strip()
    if not text:
        return None

    candidate = text.replace(":", "-", 2) if re.match(r"^\d{4}:\d{2}:\d{2}", text) else text
    candidate = candidate.replace(" ", "T", 1)

    parsed: datetime | None = None
    for fmt in (
        "%Y-%m-%dT%H:%M:%S.%f%z",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
        "%Y-%m-%d",
        "%Y-%m",
    ):
        try:
            parsed = datetime.strptime(candidate, fmt)
            break
        except ValueError:
            continue

    if parsed is None:
        # Fall back to ISO parsing, which understands offsets and Z.
        try:
            parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        except ValueError:
            return text

    if parsed.tzinfo is None:
        # No offset: nothing says which zone this is, so record it as UTC
        # wall-clock rather than shifting it.
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def classify_value(field_name: str, value: str) -> str:
    """Decide how a field value should be stored."""
    key = field_name.strip().lower()
    if key in _NUMERIC_KEYS and _NUMERIC_RE.match(value.strip()):
        return VALUE_NUMBER
    if key in _DATE_KEYS or any(hint in key for hint in _DATE_HINTS):
        if normalise_datetime(value) is not None:
            return VALUE_DATETIME
    return VALUE_TEXT


@dataclass(frozen=True)
class FieldValue:
    """One extracted metadata field."""

    field_name: str
    value: str
    value_type: str = VALUE_TEXT
    extractor: str = ""

    @classmethod
    def from_raw(cls, field_name: str, raw: object, extractor: str = "") -> "FieldValue":
        """Build a field value from whatever the extractor produced."""
        if raw is None:
            value = ""
        elif isinstance(raw, bool):
            value = "1" if raw else "0"
        elif isinstance(raw, float) and raw.is_integer():
            value = str(int(raw))
        else:
            value = str(raw)
        return cls(
            field_name=field_name,
            value=value,
            value_type=classify_value(field_name, value),
            extractor=extractor,
        )

    @property
    def is_empty(self) -> bool:
        return not self.value

    @property
    def number(self) -> float | None:
        """The value as a number, when it is stored as one."""
        if self.value_type != VALUE_NUMBER:
            return None
        try:
            return float(self.value)
        except ValueError:
            return None


@dataclass
class ExtractionResult:
    """The outcome of running one extractor over one file."""

    path: str
    extractor: str
    status: ExtractorStatus
    media_type: MediaType = MediaType.UNSUPPORTED
    fields: list[FieldValue] = field(default_factory=list)
    detail: str | None = None

    @property
    def is_ok(self) -> bool:
        return self.status is ExtractorStatus.OK

    @property
    def field_count(self) -> int:
        return len(self.fields)

    def as_dict(self) -> dict[str, str]:
        return {f.field_name: f.value for f in self.fields}


@dataclass(frozen=True)
class ExtractorInfo:
    """What PAM knows about one extractor."""

    name: str
    executable: str
    description: str
    media_types: tuple[MediaType, ...]
    available: bool
    version: str | None = None
    detail: str | None = None

    @property
    def supports_images(self) -> bool:
        return MediaType.IMAGE in self.media_types

    @property
    def supports_videos(self) -> bool:
        return MediaType.VIDEO in self.media_types

    def supports(self, media_type: MediaType) -> bool:
        return media_type in self.media_types


@dataclass
class ExtractorReport:
    """Availability of every registered extractor."""

    entries: list[ExtractorInfo] = field(default_factory=list)

    @property
    def available(self) -> list[ExtractorInfo]:
        return [e for e in self.entries if e.available]

    @property
    def missing(self) -> list[ExtractorInfo]:
        return [e for e in self.entries if not e.available]

    def by_name(self, name: str) -> ExtractorInfo | None:
        for entry in self.entries:
            if entry.name == name:
                return entry
        return None


def guess_media_type(path: str | Path) -> MediaType:
    """Classify a file by extension, defaulting to unsupported."""
    from pam.media.models import classify_media

    return classify_media(Path(path).name)