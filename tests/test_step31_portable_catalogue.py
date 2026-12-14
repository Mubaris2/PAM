"""Step 31: the encrypted portable catalogue and its viewer."""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from pam.catalogue.encryption import (  # noqa: E402
    DecryptionError,
    EncryptionHeader,
    decrypt,
    derive_key,
    encrypt,
    is_encrypted_package,
    password_strength,
)
from pam.catalogue.portable import (  # noqa: E402
    HEADER_MEMBER,
    PACKAGE_SUFFIX,
    PAYLOAD_MEMBER,
    PortableCatalogueReader,
    PortableCatalogueSession,
    PortableCatalogueWriter,
    PortableError,
)
from pam.catalogue.viewer import PortableViewer  # noqa: E402
from pam.db.schema import Database  # noqa: E402
from pam.media import MediaService  # noqa: E402
from pam.ui.catalogue.portable_panel import PortableCataloguePanel  # noqa: E402

PASSWORD = "a-good-long-password"


@pytest.fixture(scope="session", autouse=True)
def app():
    existing = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "pam.db")
    database.connect()
    database.migrate()
    yield database
    database.close()


@pytest.fixture()
def cache_dir(tmp_path) -> Path:
    directory = tmp_path / "thumbnails"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


@pytest.fixture()
def writer(db, cache_dir) -> PortableCatalogueWriter:
    from pam.catalogue.generator import CatalogueGenerator

    return PortableCatalogueWriter(
        db.connect(), generator=CatalogueGenerator(db.connect(), cache_dir=cache_dir)
    )


def make_image(path: Path, width: int = 640, height: int = 480, colour="red") -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), colour).save(path, format="JPEG")
    return path


def register(db, path: Path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    media, _ = MediaService(db.connect()).register_file(str(path), digest)
    return media


@pytest.fixture()
def one_image(db, tmp_path):
    image = make_image(tmp_path / "one.jpg")
    return register(db, image)


@pytest.fixture()
def package(db, writer, one_image, tmp_path) -> Path:
    return writer.build([one_image.media_id], PASSWORD, tmp_path / "out" / "cat")


# -- the encryption ---------------------------------------------------------


def test_the_payload_round_trips():
    encrypted = encrypt(b"the secret contents", PASSWORD)
    assert decrypt(encrypted, PASSWORD) == b"the secret contents"


def test_the_wrong_password_fails():
    encrypted = encrypt(b"the secret contents", PASSWORD)
    with pytest.raises(DecryptionError):
        decrypt(encrypted, "not the password")


def test_the_ciphertext_is_not_the_plaintext():
    encrypted = encrypt(b"the secret contents", PASSWORD)
    assert b"the secret contents" not in encrypted


def test_the_header_is_in_the_clear():
    encrypted = encrypt(b"the secret contents", PASSWORD)
    header = EncryptionHeader.parse(encrypted)
    assert header.iterations > 0
    assert len(header.salt) == 16
    assert len(header.nonce) == 12


def test_every_package_gets_its_own_salt():
    first = EncryptionHeader.parse(encrypt(b"x", PASSWORD))
    second = EncryptionHeader.parse(encrypt(b"x", PASSWORD))
    assert first.salt != second.salt


def test_every_package_gets_its_own_nonce():
    first = EncryptionHeader.parse(encrypt(b"x", PASSWORD))
    second = EncryptionHeader.parse(encrypt(b"x", PASSWORD))
    assert first.nonce != second.nonce


def test_the_same_password_gives_a_different_key_each_time():
    salt = b"0123456789abcdef"
    assert derive_key(PASSWORD, salt) != derive_key(PASSWORD, salt + b"x")


def test_a_tampered_package_is_rejected():
    encrypted = bytearray(encrypt(b"the secret contents", PASSWORD))
    encrypted[-1] ^= 0xFF
    with pytest.raises(DecryptionError):
        decrypt(bytes(encrypted), PASSWORD)


def test_a_file_that_is_not_a_catalogue_is_rejected():
    with pytest.raises(DecryptionError):
        EncryptionHeader.parse(b"not a catalogue at all, really not")


def test_the_magic_is_recognised():
    encrypted = encrypt(b"x", PASSWORD)
    assert is_encrypted_package(encrypted)
    assert not is_encrypted_package(b"something else")


def test_the_password_strength_is_scored():
    assert password_strength("") == 0
    assert password_strength(PASSWORD) >= 3


# -- the package ------------------------------------------------------------


def test_the_package_is_written(db, writer, one_image, tmp_path):
    written = writer.build([one_image.media_id], PASSWORD, tmp_path / "out" / "cat")

    assert written.exists()


def test_the_package_has_the_right_suffix(db, writer, one_image, tmp_path):
    written = writer.build([one_image.media_id], PASSWORD, tmp_path / "out" / "cat")

    assert written.suffix == PACKAGE_SUFFIX


def test_the_package_is_a_zip(db, writer, one_image, tmp_path):
    written = writer.build([one_image.media_id], PASSWORD, tmp_path / "out" / "cat")

    with zipfile.ZipFile(written) as archive:
        assert HEADER_MEMBER in archive.namelist()
        assert PAYLOAD_MEMBER in archive.namelist()


def test_the_payload_is_encrypted(db, writer, one_image, tmp_path):
    written = writer.build([one_image.media_id], PASSWORD, tmp_path / "out" / "cat")

    with zipfile.ZipFile(written) as archive:
        payload = archive.read(PAYLOAD_MEMBER)

    assert not payload.startswith(b"PK")


def test_the_header_holds_the_item_count(db, writer, one_image, tmp_path):
    written = writer.build([one_image.media_id], PASSWORD, tmp_path / "out" / "cat")

    header = PortableCatalogueReader().read_header(written)
    assert header.item_count == 1


def test_a_password_is_required(db, writer, one_image, tmp_path):
    with pytest.raises(PortableError):
        writer.build([one_image.media_id], "", tmp_path / "out" / "cat")


def test_no_unencrypted_catalogue_is_left_behind(db, writer, one_image, tmp_path):
    written = writer.build([one_image.media_id], PASSWORD, tmp_path / "out" / "cat")

    # The temporary catalogue is removed, so only the package remains.
    siblings = list(written.parent.glob("*"))
    assert siblings == [written]


# -- reading the package ----------------------------------------------------


def test_the_package_opens_with_the_password(package):
    catalogue = PortableCatalogueReader().open(package, PASSWORD)

    assert catalogue.count == 1


def test_the_wrong_password_does_not_open_the_package(package):
    with pytest.raises(PortableError):
        PortableCatalogueReader().open(package, "not the password")


def test_the_package_holds_the_metadata(package, one_image):
    catalogue = PortableCatalogueReader().open(package, PASSWORD)

    assert catalogue.items[0]["filename"] == "one.jpg"
    assert catalogue.items[0]["content_hash"] == one_image.content_hash


def test_the_package_holds_the_thumbnail(package, one_image):
    catalogue = PortableCatalogueReader().open(package, PASSWORD)

    assert catalogue.thumbnail_for(one_image.media_id)


def test_the_thumbnail_is_128_pixels(package, one_image):
    from PIL import Image

    catalogue = PortableCatalogueReader().open(package, PASSWORD)
    data = catalogue.thumbnail_for(one_image.media_id)

    with Image.open(io.BytesIO(data)) as image:
        assert max(image.size) <= 128
        assert image.format == "WEBP"


def test_the_package_never_holds_the_original_media(package):
    """A portable catalogue is a representation, not a second archive."""
    with zipfile.ZipFile(package) as archive:
        for name in archive.namelist():
            assert not name.lower().endswith((".jpg", ".jpeg", ".png", ".mp4"))


def test_the_original_bytes_are_not_in_the_package(package, tmp_path):
    original = tmp_path / "one.jpg"
    data = original.read_bytes()

    with zipfile.ZipFile(package) as archive:
        for name in archive.namelist():
            if name == PAYLOAD_MEMBER:
                continue
            assert data not in archive.read(name)


def test_a_file_that_is_not_a_package_is_rejected(tmp_path):
    stray = tmp_path / "stray.pamcat"
    stray.write_bytes(b"not a package")

    with pytest.raises(PortableError):
        PortableCatalogueReader().open(stray, PASSWORD)


def test_a_package_that_is_not_there_is_rejected(tmp_path):
    with pytest.raises(PortableError):
        PortableCatalogueReader().open(tmp_path / "missing.pamcat", PASSWORD)


# -- one unlock per session -------------------------------------------------


def test_the_session_unlocks_a_package(package):
    session = PortableCatalogueSession()

    catalogue = session.unlock(package, PASSWORD)

    assert catalogue.count == 1


def test_the_session_keeps_it_unlocked(package):
    session = PortableCatalogueSession()
    session.unlock(package, PASSWORD)

    assert session.is_unlocked(package)


def test_the_session_does_not_ask_again(package):
    session = PortableCatalogueSession()
    session.unlock(package, PASSWORD)

    # The second unlock needs no password at all.
    catalogue = session.unlock(package, "")

    assert catalogue.count == 1


def test_the_session_can_lock_a_package(package):
    session = PortableCatalogueSession()
    session.unlock(package, PASSWORD)

    session.lock(package)

    assert not session.is_unlocked(package)


def test_locking_needs_the_password_again(package):
    session = PortableCatalogueSession()
    session.unlock(package, PASSWORD)
    session.lock(package)

    with pytest.raises(PortableError):
        session.unlock(package, "not the password")


# -- the viewer -------------------------------------------------------------


def test_the_viewer_opens_a_package(package):
    viewer = PortableViewer()

    viewer.open(package, PASSWORD)

    assert viewer.count() == 1


def test_the_viewer_shows_the_items(package):
    viewer = PortableViewer()
    viewer.open(package, PASSWORD)

    entries = viewer.entries()

    assert len(entries) == 1
    assert entries[0].filename == "one.jpg"


def test_the_viewer_shows_the_thumbnail(package):
    viewer = PortableViewer()
    viewer.open(package, PASSWORD)

    assert viewer.entries()[0].has_thumbnail


def test_the_viewer_shows_the_metadata(package):
    viewer = PortableViewer()
    viewer.open(package, PASSWORD)

    assert isinstance(viewer.entries()[0].metadata, dict)


def test_the_viewer_works_without_pam(package):
    """The viewer depends on nothing but the package itself."""
    import subprocess
    import sys

    script = (
        "import sys;"
        "sys.path.insert(0, 'src');"
        "from pam.catalogue.viewer import PortableViewer;"
        f"v = PortableViewer(); v.open({str(package)!r}, {PASSWORD!r});"
        "print(v.count())"    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1"

def test_the_viewer_reports_a_wrong_password(package):
    viewer = PortableViewer()

    with pytest.raises(PortableError):
        viewer.open(package, "not the password")


def test_the_viewer_says_what_it_holds(package):
    viewer = PortableViewer()
    viewer.open(package, PASSWORD)

    assert viewer.summary().startswith("1 item")


def test_the_viewer_can_be_closed(package):
    viewer = PortableViewer()
    viewer.open(package, PASSWORD)

    viewer.close()

    assert not viewer.is_open
    assert viewer.entries() == []


# -- the panel --------------------------------------------------------------


def test_the_panel_creates_a_package(db, one_image, tmp_path):
    panel = PortableCataloguePanel()
    panel.database = db
    panel.set_media_ids([one_image.media_id])
    panel.create_path_edit.setText(str(tmp_path / "out" / "cat"))
    panel.password_edit.setText(PASSWORD)
    panel.confirm_edit.setText(PASSWORD)

    written = panel.create_package()

    assert written is not None
    assert written.exists()


def test_the_panel_refuses_mismatched_passwords(db, one_image, tmp_path):
    panel = PortableCataloguePanel()
    panel.database = db
    panel.set_media_ids([one_image.media_id])
    panel.create_path_edit.setText(str(tmp_path / "out" / "cat"))
    panel.password_edit.setText(PASSWORD)
    panel.confirm_edit.setText("something else")

    assert panel.create_package() is None
    assert not (tmp_path / "out" / "cat").exists()


def test_the_panel_refuses_an_empty_password(db, one_image, tmp_path):
    panel = PortableCataloguePanel()
    panel.database = db
    panel.set_media_ids([one_image.media_id])
    panel.create_path_edit.setText(str(tmp_path / "out" / "cat"))
    panel.password_edit.setText("")
    panel.confirm_edit.setText("")

    assert panel.create_package() is None


def test_the_panel_opens_a_package(db, one_image, tmp_path):
    panel = PortableCataloguePanel()
    panel.database = db
    panel.set_media_ids([one_image.media_id])
    panel.create_path_edit.setText(str(tmp_path / "out" / "cat"))
    panel.password_edit.setText(PASSWORD)
    panel.confirm_edit.setText(PASSWORD)
    written = panel.create_package()

    panel.open_path_edit.setText(str(written))
    panel.open_password_edit.setText(PASSWORD)

    assert panel.open_package() is True
    assert len(panel.entries()) == 1


def test_the_panel_reports_a_wrong_password(db, one_image, tmp_path):
    panel = PortableCataloguePanel()
    panel.database = db
    panel.set_media_ids([one_image.media_id])
    panel.create_path_edit.setText(str(tmp_path / "out" / "cat"))
    panel.password_edit.setText(PASSWORD)
    panel.confirm_edit.setText(PASSWORD)
    written = panel.create_package()

    panel.open_path_edit.setText(str(written))
    panel.open_password_edit.setText("not the password")

    assert panel.open_package() is False
    assert "password" in panel.status.text().lower()


def test_the_panel_locks_a_package(db, one_image, tmp_path):
    panel = PortableCataloguePanel()
    panel.database = db
    panel.set_media_ids([one_image.media_id])
    panel.create_path_edit.setText(str(tmp_path / "out" / "cat"))
    panel.password_edit.setText(PASSWORD)
    panel.confirm_edit.setText(PASSWORD)
    written = panel.create_package()

    panel.open_path_edit.setText(str(written))
    panel.open_password_edit.setText(PASSWORD)
    panel.open_package()

    panel.lock_package()

    assert not panel.is_unlocked()


def test_the_portable_tab_is_in_the_catalogue_section(db):
    from pam.ui.catalogue.panel import CataloguePanel

    panel = CataloguePanel(database=db)
    titles = [panel.tabs.tabText(i) for i in range(panel.tabs.count())]

    assert "Portable" in titles
