"""The extractor registry.

The registry is the single place that knows which extractors exist, which
are enabled, and which are available on this machine. Callers ask the
registry to extract; they never talk to a specific tool directly.
"""

from __future__ import annotations

import logging
from pathlib import Path

from pam.media.models import MediaType
from pam.metadata.extractors.exiftool import ExifToolExtractor
from pam.metadata.extractors.ffprobe import FFprobeExtractor
from pam.metadata.models import (
    ExtractorInfo,
    ExtractorReport,
    ExtractorStatus,
    ExtractionResult,
    guess_media_type,
)

logger = logging.getLogger(__name__)


class ExtractorRegistry:
    """Holds the extractors PAM knows about and which are switched on."""

    def __init__(self, extractors=None):
        self._extractors: dict[str, object] = {}
        for extractor in (extractors if extractors is not None else default_extractors()):
            self.register(extractor)

    # -- registration ----------------------------------------------------

    def register(self, extractor) -> None:
        """Add an extractor to the registry."""
        self._extractors[extractor.name] = extractor

    def unregister(self, name: str) -> None:
        """Remove an extractor from the registry."""
        self._extractors.pop(name, None)

    @property
    def names(self) -> list[str]:
        """The names of every registered extractor."""
        return list(self._extractors)

    def get(self, name: str):
        """The extractor with this name, or None."""
        return self._extractors.get(name)

    # -- enabling and disabling ------------------------------------------

    def enable(self, name: str) -> bool:
        """Switch an extractor on. Returns True when it was off before."""
        extractor = self._extractors.get(name)
        if extractor is None:
            return False
        if getattr(extractor, "enabled", True):
            return False
        extractor.enabled = True  # type: ignore[attr-defined]
        logger.info("Enabled extractor %s", name)
        return True

    def disable(self, name: str) -> bool:
        """Switch an extractor off. Returns True when it was on before."""
        extractor = self._extractors.get(name)
        if extractor is None:
            return False
        if not getattr(extractor, "enabled", True):
            return False
        extractor.enabled = False  # type: ignore[attr-defined]
        logger.info("Disabled extractor %s", name)
        return True

    def is_enabled(self, name: str) -> bool:
        """True when the named extractor is switched on."""
        extractor = self._extractors.get(name)
        if extractor is None:
            return False
        return bool(getattr(extractor, "enabled", True))

    def set_enabled(self, name: str, enabled: bool) -> bool:
        """Switch an extractor on or off."""
        if enabled:
            return self.enable(name)
        return self.disable(name)

    # -- availability ----------------------------------------------------

    def info(self, name: str) -> ExtractorInfo | None:
        """Describe one extractor."""
        extractor = self._extractors.get(name)
        if extractor is None:
            return None
        return extractor.info()  # type: ignore[attr-defined]

    def report(self) -> ExtractorReport:
        """Describe every extractor and its availability."""
        entries: list[ExtractorInfo] = []
        for extractor in self._extractors.values():
            entries.append(extractor.info())  # type: ignore[attr-defined]
        return ExtractorReport(entries=entries)

    def missing(self) -> list[str]:
        """Names of extractors that are registered but not installed."""
        return [info.name for info in self.report().missing]

    def available(self) -> list[str]:
        """Names of extractors that are installed and usable."""
        return [info.name for info in self.report().available]

    # -- extraction ------------------------------------------------------

    def extractors_for(self, media_type: MediaType) -> list:
        """The enabled extractors that handle this media type."""
        chosen = []
        for extractor in self._extractors.values():
            if not getattr(extractor, "enabled", True):
                continue
            types = getattr(extractor, "media_types", ())
            if media_type in types:
                chosen.append(extractor)
        return chosen

    def extract(
        self,
        path: str | Path,
        media_type: MediaType | None = None,
    ) -> list[ExtractionResult]:
        """Run every suitable enabled extractor over one file.

        Each extractor reports its own status, so a missing tool is reported
        rather than raised: one missing extractor must not stop the others.
        """
        file_path = Path(path)
        resolved = media_type if media_type is not None else guess_media_type(file_path)

        if resolved is MediaType.UNSUPPORTED:
            return [
                ExtractionResult(
                    path=str(file_path),
                    extractor="none",
                    status=ExtractorStatus.SKIPPED,
                    media_type=resolved,
                    detail="No extractor handles this file type",
                )
            ]

        results: list[ExtractionResult] = []
        for extractor in self.extractors_for(resolved):
            try:
                results.append(extractor.extract(file_path))  # type: ignore[attr-defined]
            except Exception as exc:  # pragma: no cover - defensive
                logger.exception("Extractor %s crashed", extractor.name)
                results.append(
                    ExtractionResult(
                        path=str(file_path),
                        extractor=extractor.name,
                        status=ExtractorStatus.FAILED,
                        media_type=resolved,
                        detail=f"Extractor failed: {exc}",
                    )
                )
        return results


def default_extractors() -> list:
    """The extractors PAM ships with."""
    return [ExifToolExtractor(), FFprobeExtractor()]
