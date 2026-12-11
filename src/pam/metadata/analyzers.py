"""Turning metadata into tag candidates.

An analyzer looks at what was extracted from a file and proposes tag
names. It never assigns anything itself — it only produces
*candidates*, which the user then reviews. That separation is the
point: the spec is explicit that automatic suggestions must never take
the user's ability to review or correct them away.

Each analyzer is small and independent, and each says *why* it made a
suggestion, so the review screen can explain itself rather than showing
a bare list of words.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterable, Protocol

from pam.media.models import LogicalMedia, MediaType
from pam.metadata.models import normalise_datetime


class SuggestionSource(str, enum.Enum):
    """Where a suggestion came from."""

    DATE = "date"
    LOCATION = "location"
    MEDIA_TYPE = "media_type"
    CAMERA = "camera"
    FILENAME = "filename"


#: Seasons, with the months each one covers (northern hemisphere, which
#: is the assumption the archive makes unless told otherwise).
SEASONS = (
    ("winter", (12, 1, 2)),
    ("spring", (3, 4, 5)),
    ("summer", (6, 7, 8)),
    ("autumn", (9, 10, 11)),
)

#: Field-name fragments that mark a capture date.
DATE_FIELD_KEYS = (
    "datetimeoriginal",
    "creationtime",
    "creation_time",
    "createdate",
    "create_date",
    "datetime",
    "filedate",
)

#: Field-name fragments that mark a camera model.
CAMERA_MODEL_KEYS = ("model",)

#: Field-name fragments that mark a camera maker.
CAMERA_MAKER_KEYS = ("make",)

#: Field-name fragments for the place, most specific first.
LOCATION_FIELD_KEYS = (
    "city",
    "state",
    "province",
    "region",
    "country",
    "location",
    "sublocation",
)

#: Field-name fragments that mark the presence of GPS coordinates.
GPS_FIELD_KEYS = ("gpslatitude", "gpslongitude", "gpsposition")


@dataclass(frozen=True)
class TagCandidate:
    """One proposed tag name, with the reason it was proposed."""

    name: str
    source: SuggestionSource
    reason: str = ""
    confidence: float = 1.0

    @property
    def key(self) -> str:
        """The name in a comparable form, so duplicates can be spotted."""
        return self.name.strip().lower()


class MetadataAnalyzer(Protocol):
    """Something that can propose tag names for one media item."""

    source: SuggestionSource

    def analyze(
        self,
        media: LogicalMedia | None,
        fields: dict[str, str | None],
    ) -> list[TagCandidate]:
        """The candidates this analyzer proposes."""


def find_field(
    fields: dict[str, str | None], keys: Iterable[str]
) -> tuple[str | None, str | None]:
    """Find the first field whose name ends with one of ``keys``.

    ExifTool writes the same fact under several group prefixes
    (``EXIF:Model``, ``IFD0:Model``), and ffprobe uses its own names,
    so matching on the tail of the field name is more robust than
    listing every spelling.

    Returns the matched field name and its value, or ``(None, None)``.
    """
    for key in keys:
        for name, value in fields.items():
            if name is None:
                continue
            tail = name.split(":")[-1].strip().lower().replace(" ", "")
            if tail == key or tail.endswith(key):
                if value is not None and str(value).strip():
                    return name, str(value).strip()
    return None, None


class DateAnalyzer:
    """Suggests the year and the season a photo was taken in."""

    source = SuggestionSource.DATE

    def analyze(
        self,
        media: LogicalMedia | None,
        fields: dict[str, str | None],
    ) -> list[TagCandidate]:
        _name, raw = find_field(fields, DATE_FIELD_KEYS)
        if not raw:
            return []

        moment = self._parse(raw)
        if moment is None:
            return []

        candidates = [
            TagCandidate(
                name=str(moment.year),
                source=self.source,
                reason=f"Taken in {moment.year}",
            )
        ]

        for season, months in SEASONS:
            if moment.month in months:
                candidates.append(
                    TagCandidate(
                        name=season,
                        source=self.source,
                        reason=f"Taken in {moment.year} ({season})",
                        confidence=0.8,
                    )
                )
                break

        return candidates

    @staticmethod
    def _parse(raw: str) -> datetime | None:
        """Parse a date, returning None rather than guessing.

        ``normalise_datetime`` hands back the text unchanged when it
        cannot parse it confidently, so a second attempt on the
        normalised text is made, and if that also fails the date is
        simply not used. A wrong year tag is worse than no year tag.
        """
        for text in (raw, normalise_datetime(raw) or ""):
            if not text:
                continue
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                continue
        return None


class LocationAnalyzer:
    """Suggests a place tag from the location fields."""

    source = SuggestionSource.LOCATION

    def analyze(
        self,
        media: LogicalMedia | None,
        fields: dict[str, str | None],
    ) -> list[TagCandidate]:
        candidates: list[TagCandidate] = []

        for key in LOCATION_FIELD_KEYS:
            name, value = find_field(fields, (key,))
            if not value:
                continue
            cleaned = self._clean(value)
            if not cleaned:
                continue
            candidates.append(
                TagCandidate(
                    name=cleaned,
                    source=self.source,
                    reason=f"Recorded location: {cleaned}",
                    confidence=0.9,
                )
            )

        gps_name, _gps_value = find_field(fields, GPS_FIELD_KEYS)
        if gps_name:
            candidates.append(
                TagCandidate(
                    name="geotagged",
                    source=self.source,
                    reason="The file carries GPS coordinates",
                    confidence=0.7,
                )
            )

        return candidates

    @staticmethod
    def _clean(value: str) -> str:
        """Turn a place name into a tag name.

        Commas are dropped ("Mumbai, India" becomes two separate
        candidates rather than one long one), and the rest is kept as
        the user would recognise it.
        """
        text = value.strip().strip(",")
        if not text:
            return ""
        if "," in text:
            text = text.split(",", 1)[0].strip()
        return text


class MediaTypeAnalyzer:
    """Suggests the kind of file, which helps separate photos from clips."""

    source = SuggestionSource.MEDIA_TYPE

    def analyze(
        self,
        media: LogicalMedia | None,
        fields: dict[str, str | None],
    ) -> list[TagCandidate]:
        if media is None:
            return []
        if media.media_type is MediaType.IMAGE:
            return [
                TagCandidate(
                    name="photo",
                    source=self.source,
                    reason="The file is an image",
                )
            ]
        if media.media_type is MediaType.VIDEO:
            return [
                TagCandidate(
                    name="video",
                    source=self.source,
                    reason="The file is a video",
                )
            ]
        return []


class CameraAnalyzer:
    """Suggests the camera that took the photo."""

    source = SuggestionSource.CAMERA

    def analyze(
        self,
        media: LogicalMedia | None,
        fields: dict[str, str | None],
    ) -> list[TagCandidate]:
        _model_name, model = find_field(fields, CAMERA_MODEL_KEYS)
        _maker_name, maker = find_field(fields, CAMERA_MAKER_KEYS)

        if not model:
            return []

        name = model.strip()
        if maker and not name.lower().startswith(maker.strip().lower()):
            name = f"{maker.strip()} {name}"

        return [
            TagCandidate(
                name=name,
                source=self.source,
                reason=f"Taken with {name}",
                confidence=0.9,
            )
        ]


class FilenameAnalyzer:
    """Suggests a tag from a folder in the original path.

    The path an item was ingested from often says where it belongs
    ("2024/Holiday/") even when the file itself carries no location.
    Only the *directory* is used; the filename is skipped, because
    ``IMG_1234.jpg`` is noise rather than a description.
    """

    source = SuggestionSource.FILENAME

    def analyze(
        self,
        media: LogicalMedia | None,
        fields: dict[str, str | None],
    ) -> list[TagCandidate]:
        if media is None or not media.original_source_path:
            return []

        candidates: list[TagCandidate] = []
        for line in media.original_source_path.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [part for part in line.replace("\\", "/").split("/")[:-1] if part]
            if not parts:
                continue
            folder = parts[-1].strip()
            if not folder or folder.startswith("."):
                continue
            candidates.append(
                TagCandidate(
                    name=folder,
                    source=self.source,
                    reason=f"From the folder {folder}",
                    confidence=0.6,
                )
            )
        return candidates


@dataclass
class AnalyzerRegistry:
    """The analyzers PAM runs, in order."""

    analyzers: list[MetadataAnalyzer] = field(default_factory=list)

    @classmethod
    def default(cls) -> "AnalyzerRegistry":
        return cls(
            analyzers=[
                DateAnalyzer(),
                LocationAnalyzer(),
                MediaTypeAnalyzer(),
                CameraAnalyzer(),
                FilenameAnalyzer(),
            ]
        )

    def analyze(
        self,
        media: LogicalMedia | None,
        fields: dict[str, str | None],
    ) -> list[TagCandidate]:
        """Every candidate from every analyzer, without duplicates.

        When two analyzers propose the same name, the one with more
        confidence wins — a date read from the EXIF data is a better
        reason to tag something "2024" than the name of a folder.
        """
        best: dict[str, TagCandidate] = {}
        for analyzer in self.analyzers:
            for candidate in analyzer.analyze(media, fields):
                existing = best.get(candidate.key)
                if existing is None or candidate.confidence > existing.confidence:
                    best[candidate.key] = candidate
        return sorted(
            best.values(),
            key=lambda c: (-c.confidence, c.name.lower()),
        )
