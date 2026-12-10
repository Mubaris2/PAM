"""Content hashing and logical media identity."""

from pam.media.filenames import (
    archive_relative_path,
    find_existing_collision,
    resolve_collision_in_directory,
    target_path_for,
    unique_filename,
)
from pam.media.hasher import (
    HASH_ALGORITHM,
    HashResult,
    HashingError,
    hash_bytes,
    hash_file,
    hashes_match,
)
from pam.media.models import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    LogicalMedia,
    MediaRepository,
    MediaType,
    classify_media,
    sanitize_filename,
)
from pam.media.repository import MediaService, new_media_id

__all__ = [
    "HASH_ALGORITHM",
    "IMAGE_EXTENSIONS",
    "VIDEO_EXTENSIONS",
    "HashResult",
    "HashingError",
    "LogicalMedia",
    "MediaRepository",
    "MediaService",
    "MediaType",
    "archive_relative_path",
    "classify_media",
    "find_existing_collision",
    "hash_bytes",
    "hash_file",
    "hashes_match",
    "new_media_id",
    "resolve_collision_in_directory",
    "sanitize_filename",
    "target_path_for",
    "unique_filename",
]
