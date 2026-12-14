"""Password-based encryption for the portable catalogue.

The portable catalogue is meant to be carried around — on a memory stick,
in an email attachment, on someone else's computer — so the metadata and
thumbnails inside it are encrypted with a password the user chooses.

**The scheme.** A password is turned into a key with PBKDF2-HMAC-SHA256,
and the catalogue is encrypted with AES-256 in GCM mode. GCM is
*authenticated* as well as encrypted: a package that has been tampered
with fails to open rather than opening with garbage in it. The salt is
random for every package, so the same password produces a different
key every time and a stolen package cannot be attacked with a table of
pre-computed keys.

**The header.** A package starts with a fixed header, in this order:

===============  =========  =========================================
Field            Bytes      What it is
===============  =========  =========================================
magic            8          ``PAMCAT01`` — identifies the file
version          1          The header format version
algorithm        1          1 means PBKDF2-HMAC-SHA256 + AES-256-GCM
iterations       4          The PBKDF2 round count
salt length      2          Always 16
nonce length     2          Always 12
reserved         2          Zero, for future use
salt             16         The random salt
nonce            12         The random nonce
ciphertext       rest        The encrypted payload
===============  =========  =========================================

The salt and the nonce are **not** secret — they have to be stored in
the clear so the right key and the right starting point can be found.
Everything else in the package is encrypted.

**Why the iteration count is stored.** It is part of how the key was
derived, so a package written by a future version of PAM with a higher
count still opens. The count is read back from the header rather than
assumed.
"""

from __future__ import annotations

import enum
import hmac
import logging
import os
import struct
from dataclasses import dataclass

logger = logging.getLogger(__name__)


#: The bytes every package starts with.
MAGIC = b"PAMCAT01"

#: The header format version this module writes.
FORMAT_VERSION = 1

#: The identifier for PBKDF2-HMAC-SHA256 with AES-256-GCM.
ALGORITHM_PBKDF2_AES_GCM = 1

#: The number of PBKDF2 rounds used when none is given.
DEFAULT_ITERATIONS = 480_000

#: The length of the random salt, in bytes.
SALT_LENGTH = 16

#: The length of the GCM nonce, in bytes.
NONCE_LENGTH = 12

#: The length of the derived key, in bytes. AES-256 uses 32.
KEY_LENGTH = 32

#: The fixed part of the header, before the salt and the nonce:
#: magic (8), version (1), algorithm (1), iterations (4), salt
#: length (2), nonce length (2), reserved (2).
_FIXED_HEADER = struct.Struct(">8sBBIHHH")


class DecryptionError(Exception):
    """Raised when a package cannot be opened.

    The message never says *which* check failed, so a wrong password and
    a tampered package look the same from the outside.
    """


class EncryptionAlgorithm(str, enum.Enum):
    """How the payload was encrypted."""

    PBKDF2_AES_GCM = "pbkdf2-aes-256-gcm"

    @property
    def identifier(self) -> int:
        return ALGORITHM_PBKDF2_AES_GCM


@dataclass(frozen=True)
class EncryptionHeader:
    """The clear-text header at the start of a package."""

    version: int = FORMAT_VERSION
    algorithm: int = ALGORITHM_PBKDF2_AES_GCM
    iterations: int = DEFAULT_ITERATIONS
    salt: bytes = b""
    nonce: bytes = b""

    def to_bytes(self) -> bytes:
        """The header as it is written to the file."""
        return (
            _FIXED_HEADER.pack(
                MAGIC,
                self.version,
                self.algorithm,
                self.iterations,
                len(self.salt),
                len(self.nonce),
                0,
            )
            + self.salt
            + self.nonce
        )

    @staticmethod
    def parse(raw: bytes) -> "EncryptionHeader":
        """Read a header back.

        A header that is not a PAM catalogue header is rejected here,
        before any key is derived — there is no point doing a slow
        derivation for a file that is not ours.
        """
        size = _FIXED_HEADER.size
        if len(raw) < size:
            raise DecryptionError("This file is too short to be a catalogue")

        magic, version, algorithm, iterations, salt_len, nonce_len, _reserved = (
            _FIXED_HEADER.unpack(raw[:size])
        )

        if magic != MAGIC:
            raise DecryptionError("This file is not a PAM portable catalogue")

        if version != FORMAT_VERSION:
            raise DecryptionError(
                f"This catalogue uses header version {version}, which this "
                f"version of PAM does not understand"
            )

        if algorithm != ALGORITHM_PBKDF2_AES_GCM:
            raise DecryptionError(
                f"This catalogue uses an unknown encryption algorithm ({algorithm})"
            )

        if salt_len != SALT_LENGTH or nonce_len != NONCE_LENGTH:
            raise DecryptionError("This catalogue's header is malformed")

        start = size
        salt = raw[start : start + salt_len]
        nonce = raw[start + salt_len : start + salt_len + nonce_len]

        if len(salt) != salt_len or len(nonce) != nonce_len:
            raise DecryptionError("This catalogue's header is truncated")

        return EncryptionHeader(
            version=version,
            algorithm=algorithm,
            iterations=iterations,
            salt=salt,
            nonce=nonce,
        )


def derive_key(
    password: str,
    salt: bytes,
    iterations: int = DEFAULT_ITERATIONS,
) -> bytes:
    """Turn a password into a 256-bit key.

    PBKDF2-HMAC-SHA256 with the package's own salt. The iteration count
    is high on purpose: it is what makes a stolen package expensive to
    attack with guesses at the password.
    """
    if not password:
        raise ValueError("A password is required")

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=KEY_LENGTH,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(password.encode("utf-8"))


def encrypt(
    plaintext: bytes,
    password: str,
    iterations: int = DEFAULT_ITERATIONS,
) -> bytes:
    """Encrypt a payload with a password.

    The returned bytes are the whole file: the clear header, then the
    ciphertext.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(SALT_LENGTH)
    nonce = os.urandom(NONCE_LENGTH)

    header = EncryptionHeader(
        iterations=iterations,
        salt=salt,
        nonce=nonce,
    )

    key = derive_key(password, salt, iterations)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, header.to_bytes())

    return header.to_bytes() + ciphertext


def decrypt(package: bytes, password: str) -> bytes:
    """Decrypt a package with a password.

    The wrong password and a tampered package both raise
    :class:`DecryptionError`, and neither says which it was — that
    difference would tell an attacker which half of the guess was right.
    """
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    header = EncryptionHeader.parse(package)
    body = package[_FIXED_HEADER.size + SALT_LENGTH + NONCE_LENGTH :]

    try:
        key = derive_key(password, header.salt, header.iterations)
    except ValueError as exc:
        raise DecryptionError("A password is required") from exc

    try:
        return AESGCM(key).decrypt(header.nonce, body, header.to_bytes())
    except Exception as exc:  # noqa: BLE001 - cryptography raises InvalidTag
        raise DecryptionError(
            "The catalogue could not be opened. The password may be wrong, "
            "or the file may have been changed."
        ) from exc


def is_encrypted_package(raw: bytes) -> bool:
    """True when the bytes look like an encrypted PAM catalogue."""
    return raw[: len(MAGIC)] == MAGIC


def password_strength(password: str) -> int:
    """A rough 0–4 score for a password.

    This is guidance, not a gate: the user may well have a reason for
    the password they chose, and PAM's job is to make the package
    safe, not to argue.
    """
    if not password:
        return 0

    score = 0
    length = len(password)
    if length >= 8:
        score += 1
    if length >= 12:
        score += 1
    if any(c.isdigit() for c in password) and any(c.isalpha() for c in password):
        score += 1
    if any(not c.isalnum() for c in password):
        score += 1
    return min(score, 4)


def password_matches(candidate: str, expected: str) -> bool:
    """Compare two passwords without leaking their difference by timing.

    ``hmac.compare_digest`` is used rather than ``==`` so the time
    taken does not depend on how many leading characters match.
    """
    return hmac.compare_digest(
        candidate.encode("utf-8"), expected.encode("utf-8")
    )


__all__ = [
    "ALGORITHM_PBKDF2_AES_GCM",
    "DEFAULT_ITERATIONS",
    "DecryptionError",
    "EncryptionAlgorithm",
    "EncryptionHeader",
    "FORMAT_VERSION",
    "KEY_LENGTH",
    "MAGIC",
    "NONCE_LENGTH",
    "SALT_LENGTH",
    "decrypt",
    "derive_key",
    "encrypt",
    "is_encrypted_package",
    "password_matches",
    "password_strength",
]
