"""Reading a portable catalogue without PAM.

The point of a portable catalogue is that it can be used **independently
of the PAM installation** — on a computer that has never heard of PAM,
with no database and no archive behind it. So this module has no
dependency on the database, on the metadata layers, or on anything else
PAM owns. It reads a package, and it gives back plain data.

That is also why the viewer is a separate module from the rest of the
catalogue code. The generator needs PAM; the viewer needs nothing.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from pam.catalogue.portable import (
    PortableCatalogue,
    PortableCatalogueReader,
    PortableError,
)

logger = logging.getLogger(__name__)


@dataclass
class CatalogueEntry:
    """One item as the viewer shows it."""

    media_id: str
    filename: str
    media_type: str
    content_hash: str = ""
    size_bytes: int | None = None
    metadata: dict = field(default_factory=dict)
    #: The thumbnail bytes, when the item has one.
    thumbnail: bytes | None = None

    @property
    def has_thumbnail(self) -> bool:
        return bool(self.thumbnail)

    def metadata_rows(self) -> list[tuple[str, str]]:
        """The metadata as label/value pairs, for display."""
        rows: list[tuple[str, str]] = []
        for name, value in sorted(self.metadata.items()):
            if value is None or value == "":
                continue
            rows.append((name.replace("_", " ").capitalize(), str(value)))
        return rows


class PortableViewer:
    """Opens a portable catalogue and shows what is inside.

    The viewer holds the *unlocked catalogue*, never the password: once
    the package is open there is no reason to keep the secret in
    memory, and keeping it would be one more thing to leak.
    """

    def __init__(self, reader: PortableCatalogueReader | None = None):
        self.reader = reader or PortableCatalogueReader()
        self.catalogue: PortableCatalogue | None = None
        self.package_path: Path | None = None

    # -- opening -----------------------------------------------------------

    def open(self, package: Path | str, password: str) -> PortableCatalogue:
        """Unlock a package and read it.

        The password is used and then forgotten.
        """
        catalogue = self.reader.open(package, password)
        self.catalogue = catalogue
        self.package_path = Path(package)
        return catalogue

    def close(self) -> None:
        """Close the catalogue and forget it."""
        self.catalogue = None
        self.package_path = None

    @property
    def is_open(self) -> bool:
        return self.catalogue is not None

    # -- reading -----------------------------------------------------------

    def entries(self) -> list[CatalogueEntry]:
        """The items in the catalogue."""
        if self.catalogue is None:
            return []

        entries: list[CatalogueEntry] = []
        for item in self.catalogue.items:
            media_id = str(item.get("media_id") or "")
            entries.append(
                CatalogueEntry(
                    media_id=media_id,
                    filename=str(item.get("filename") or ""),
                    media_type=str(item.get("media_type") or ""),
                    content_hash=str(item.get("content_hash") or ""),
                    size_bytes=item.get("size_bytes"),
                    metadata=dict(item.get("metadata") or {}),
                    thumbnail=self.catalogue.thumbnail_for(media_id),
                )
            )
        return entries

    def entry(self, media_id: str) -> CatalogueEntry | None:
        """One item, by its media id."""
        for entry in self.entries():
            if entry.media_id == media_id:
                return entry
        return None

    def count(self) -> int:
        """How many items the catalogue holds."""
        return 0 if self.catalogue is None else self.catalogue.count

    @property
    def item_count(self) -> int:
        """How many items the catalogue holds."""
        return self.count()

    def summary(self) -> str:
        """A one-line account of the catalogue."""
        if self.catalogue is None:
            return "No catalogue is open"

        count = self.count()
        noun = "item" if count == 1 else "items"
        header = self.catalogue.header
        made = header.generated_at if header is not None else ""
        return f"{count} {noun}" + (f", made {made}" if made else "")


__all__ = ["CatalogueEntry", "PortableViewer"]
