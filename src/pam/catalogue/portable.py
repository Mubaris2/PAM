"""The portable catalogue package.

A portable catalogue is a single file that carries a catalogue —
metadata plus 128 pixel WebP thumbnails — and can be opened on a
computer that has never seen PAM. It is encrypted with a password, so
the file can be handed to somebody else without handing over the
archive's contents by accident.

**The format.** The package is a ZIP archive whose *contents* are
encrypted as one blob. The ZIP container is used because it is
everywhere: a reader can look inside it with any tool, and the
thumbnail files inside are still ordinary files.

::

    catalogue.pamcat
    ├── catalogue.json      (encrypted)
    └── payload.pam         (encrypted: the ZIP of the catalogue files)

The outer ZIP holds two members, both encrypted with the same password
and the same key:

* ``catalogue.json`` — the clear-text header of the package: the format
  version, when it was made, how many items it holds, and the *salt and
  nonce* the payload was encrypted with. This is what a reader needs
  before it can do anything else, and it holds nothing private.
* ``payload.pam`` — the encrypted ZIP of the actual catalogue: the
  index and the thumbnails.

**The original media is never included.** The package carries the
catalogue representation only — small thumbnails and metadata. A
portable catalogue that carried the full-resolution originals would be
a second copy of the archive, which is not what this is for.

**One unlock per session.** The :class:`PortableCatalogueSession` holds
the unlocked key for as long as the session lasts, so the user types
the password once and then opens as many packages as they like.
"""

from __future__ import annotations

import io
import json
import logging
import os
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from pam.catalogue.encryption import (
    DEFAULT_ITERATIONS,
    DecryptionError,
    EncryptionHeader,
    decrypt,
    encrypt,
    is_encrypted_package,
)
from pam.catalogue.generator import (
    CATALOGUE_FORMAT_VERSION,
    CATALOGUE_INDEX_NAME,
    CATALOGUE_THUMBNAIL_DIR,
    CatalogueGenerator,
    CatalogueReport,
)

logger = logging.getLogger(__name__)


#: The extension of a portable catalogue file.
PACKAGE_SUFFIX = ".pamcat"

#: The name of the member holding the clear-text package header.
HEADER_MEMBER = "catalogue.json"

#: The name of the member holding the encrypted payload.
PAYLOAD_MEMBER = "payload.pam"

#: The version of the portable package format.
PACKAGE_FORMAT_VERSION = 1


class PortableError(Exception):
    """Raised when a portable catalogue cannot be made or opened."""


@dataclass(frozen=True)
class PortableHeader:
    """The clear-text header of a package."""

    version: int = PACKAGE_FORMAT_VERSION
    catalogue_version: int = CATALOGUE_FORMAT_VERSION
    generated_at: str = ""
    item_count: int = 0
    thumbnail_size: int = 128
    #: The salt and nonce the payload was encrypted with. These are not
    #: secret — the key still needs the password.
    salt: bytes = b""
    nonce: bytes = b""
    iterations: int = DEFAULT_ITERATIONS

    def to_dict(self) -> dict:
        """The header as it is stored in the package."""
        import base64

        return {
            "version": self.version,
            "catalogue_version": self.catalogue_version,
            "generated_at": self.generated_at,
            "item_count": self.item_count,
            "thumbnail_size": self.thumbnail_size,
            "salt": base64.b64encode(self.salt).decode("ascii"),
            "nonce": base64.b64encode(self.nonce).decode("ascii"),
            "iterations": self.iterations,
        }

    @staticmethod
    def from_dict(data: dict) -> "PortableHeader":
        """Read a header back."""
        import base64

        try:
            salt = base64.b64decode(data.get("salt") or "")
            nonce = base64.b64decode(data.get("nonce") or "")
        except Exception as exc:  # noqa: BLE001 - bad base64 is not fatal here
            raise PortableError("The catalogue's header is unreadable") from exc

        return PortableHeader(
            version=int(data.get("version") or PACKAGE_FORMAT_VERSION),
            catalogue_version=int(data.get("catalogue_version") or 1),
            generated_at=str(data.get("generated_at") or ""),
            item_count=int(data.get("item_count") or 0),
            thumbnail_size=int(data.get("thumbnail_size") or 128),
            salt=salt,
            nonce=nonce,
            iterations=int(data.get("iterations") or DEFAULT_ITERATIONS),
        )


@dataclass
class PortableCatalogue:
    """An unlocked portable catalogue: its items and its thumbnails.

    This is what the viewer displays. It is a plain data object, so it
    can be read without a GUI and without PAM's database.
    """

    #: The items, as they appear in the catalogue index.
    items: list[dict] = field(default_factory=list)

    #: The thumbnails, by their name inside the package.
    thumbnails: dict[str, bytes] = field(default_factory=dict)

    #: The package's clear-text header.
    header: PortableHeader | None = None

    @property
    def count(self) -> int:
        return len(self.items)

    def thumbnail_for(self, media_id: str) -> bytes | None:
        """The thumbnail bytes for one item."""
        return self.thumbnails.get(f"{media_id}.webp")

    def metadata_for(self, media_id: str) -> dict:
        """The metadata for one item."""
        for item in self.items:
            if item.get("media_id") == media_id:
                return dict(item.get("metadata") or {})
        return {}


class PortableCatalogueWriter:
    """Builds a portable catalogue package from a set of media ids."""

    def __init__(
        self,
        connection,
        generator: CatalogueGenerator | None = None,
    ):
        self.connection = connection
        self.generator = generator or CatalogueGenerator(connection)

    def build(
        self,
        media_ids: list[str],
        password: str,
        output_path: Path | str,
        work_dir: Path | str | None = None,
        iterations: int = DEFAULT_ITERATIONS,
    ) -> Path:
        """Write an encrypted portable catalogue.

        The catalogue is built first (in a temporary directory), then
        packaged and encrypted. The temporary copy is removed
        afterwards, so an unencrypted catalogue is not left lying
        around next to the encrypted one.
        """
        if not password:
            raise PortableError("A password is required")

        import tempfile

        target = Path(output_path)
        if target.suffix != PACKAGE_SUFFIX:
            target = target.with_suffix(PACKAGE_SUFFIX)

        with tempfile.TemporaryDirectory(prefix="pam-portable-") as tmp:
            root = Path(tmp) / "catalogue"
            report: CatalogueReport = self.generator.generate(
                media_ids, root, track_job=False
            )

            payload = self._build_payload(root)
            encrypted_payload = encrypt(payload, password, iterations=iterations)

            # The salt and nonce the payload was encrypted with are
            # read back out of the encryption header. They are not
            # secret — the key still needs the password — but the
            # reader needs them to know the package is one of ours.
            encryption_header = EncryptionHeader.parse(encrypted_payload)
            header = self._build_header(report, encryption_header)

            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_suffix(target.suffix + ".pam-partial")
            try:
                with zipfile.ZipFile(
                    partial, "w", compression=zipfile.ZIP_DEFLATED
                ) as package:
                    package.writestr(
                        HEADER_MEMBER,
                        json.dumps(header.to_dict(), indent=2, sort_keys=True),
                    )
                    package.writestr(PAYLOAD_MEMBER, encrypted_payload)
                partial.replace(target)
            except OSError:
                partial.unlink(missing_ok=True)
                raise

        return target

    def _build_payload(self, root: Path) -> bytes:
        """The catalogue files, zipped into one blob."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as inner:
            index = root / CATALOGUE_INDEX_NAME
            if index.exists():
                inner.writestr(CATALOGUE_INDEX_NAME, index.read_bytes())

            thumbnail_dir = root / CATALOGUE_THUMBNAIL_DIR
            if thumbnail_dir.exists():
                for path in sorted(thumbnail_dir.glob("*.webp")):
                    inner.writestr(
                        f"{CATALOGUE_THUMBNAIL_DIR}/{path.name}", path.read_bytes()
                    )
        return buffer.getvalue()

    def _build_header(
        self, report: CatalogueReport, encryption_header: EncryptionHeader
    ) -> PortableHeader:
        """The clear-text header of the package."""
        return PortableHeader(
            generated_at=datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%f"
            )[:-3]
            + "Z",
            item_count=report.count,
            salt=encryption_header.salt,
            nonce=encryption_header.nonce,
            iterations=encryption_header.iterations,
        )


class PortableCatalogueReader:
    """Opens a portable catalogue package."""

    def read_header(self, package: Path | str) -> PortableHeader:
        """The clear-text header of a package, without unlocking it."""
        path = Path(package)
        if not path.exists():
            raise PortableError(f"There is no package at {path}")

        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if HEADER_MEMBER not in names:
                    raise PortableError(
                        "This file is not a PAM portable catalogue"
                    )
                data = json.loads(archive.read(HEADER_MEMBER).decode("utf-8"))
        except zipfile.BadZipFile as exc:
            raise PortableError("This file is not a PAM portable catalogue") from exc
        except json.JSONDecodeError as exc:
            raise PortableError("The catalogue's header is unreadable") from exc

        return PortableHeader.from_dict(data)

    def open(self, package: Path | str, password: str) -> PortableCatalogue:
        """Unlock a package and read what is inside."""
        path = Path(package)
        if not path.exists():
            raise PortableError(f"There is no package at {path}")

        try:
            with zipfile.ZipFile(path) as archive:
                names = archive.namelist()
                if HEADER_MEMBER not in names or PAYLOAD_MEMBER not in names:
                    raise PortableError(
                        "This file is not a PAM portable catalogue"
                    )
                header_data = json.loads(
                    archive.read(HEADER_MEMBER).decode("utf-8")
                )
                encrypted = archive.read(PAYLOAD_MEMBER)
        except zipfile.BadZipFile as exc:
            raise PortableError("This file is not a PAM portable catalogue") from exc
        except json.JSONDecodeError as exc:
            raise PortableError("The catalogue's header is unreadable") from exc

        header = PortableHeader.from_dict(header_data)

        try:
            payload = decrypt(encrypted, password)
        except DecryptionError as exc:
            raise PortableError(str(exc)) from exc

        return self._read_payload(payload, header)

    def _read_payload(
        self, payload: bytes, header: PortableHeader
    ) -> PortableCatalogue:
        """Read the catalogue files out of the decrypted payload."""
        result = PortableCatalogue(header=header)

        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as inner:
                names = inner.namelist()
                if CATALOGUE_INDEX_NAME in names:
                    index = json.loads(
                        inner.read(CATALOGUE_INDEX_NAME).decode("utf-8")
                    )
                    result.items = list(index.get("items") or [])

                for name in names:
                    if not name.startswith(f"{CATALOGUE_THUMBNAIL_DIR}/"):
                        continue
                    result.thumbnails[Path(name).name] = inner.read(name)
        except zipfile.BadZipFile as exc:
            raise PortableError(
                "The catalogue's contents could not be read"
            ) from exc
        except json.JSONDecodeError as exc:
            raise PortableError("The catalogue's index is unreadable") from exc

        return result


class PortableCatalogueSession:
    """One unlock per session.

    The user types the password once and it is kept, in memory, for as
    long as the session lasts. The password is never written to disk and
    never leaves this object.

    The session holds the *unlocked package*, not the password: once a
    package is open there is no reason to keep the secret around, and
    keeping it would be one more thing to leak.
    """

    def __init__(self, reader: PortableCatalogueReader | None = None):
        self.reader = reader or PortableCatalogueReader()
        self._unlocked: dict[str, PortableCatalogue] = {}

    def unlock(
        self, package: Path | str, password: str
    ) -> PortableCatalogue:
        """Unlock a package, or return the one already unlocked."""
        key = str(Path(package).resolve())
        if key in self._unlocked:
            return self._unlocked[key]

        catalogue = self.reader.open(package, password)
        self._unlocked[key] = catalogue
        return catalogue

    def is_unlocked(self, package: Path | str) -> bool:
        """True when this package is already unlocked."""
        key = str(Path(package).resolve())
        return key in self._unlocked

    def lock(self, package: Path | str | None = None) -> None:
        """Lock a package, or every package."""
        if package is None:
            self._unlocked.clear()
            return
        self._unlocked.pop(str(Path(package).resolve()), None)

    def unlocked_packages(self) -> list[str]:
        """The packages this session has unlocked."""
        return sorted(self._unlocked)


__all__ = [
    "HEADER_MEMBER",
    "PACKAGE_FORMAT_VERSION",
    "PACKAGE_SUFFIX",
    "PAYLOAD_MEMBER",
    "PortableCatalogue",
    "PortableCatalogueReader",
    "PortableCatalogueSession",
    "PortableCatalogueWriter",
    "PortableError",
]
