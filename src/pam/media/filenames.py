"""Filename handling that never overwrites an existing file."""

from __future__ import annotations

import re
from pathlib import Path

from pam.media.models import LogicalMedia, MediaType, sanitize_filename

# Suffix pattern used when a name is already taken: "photo (2).jpg".
_COLLISION_PATTERN = re.compile(r"^(?P<stem>.*?)(?: \((?P<number>\d+)\))?$")


def unique_filename(
    desired_name: str,
    existing_paths: set[str] | None = None,
    taken: set[str] | None = None,
) -> str:
    """Return a filename that does not collide with an existing file.

    The original name is preferred. When it is taken, a numeric suffix is
    added: ``photo.jpg`` becomes ``photo (2).jpg``, then ``photo (3).jpg``.

    The returned name never changes the media id; the id is what identifies
    the item, not the name on disk.
    """
    existing = existing_paths or set()
    names = taken or set()

    safe = sanitize_filename(desired_name)
    if safe not in existing and safe not in names:
        return safe

    path = Path(safe)
    suffix = path.suffix
    stem = path.stem

    # If the name already carries a "(n)" suffix, continue from that number.
    match = _COLLISION_PATTERN.match(stem)
    if match and match.group("number"):
        stem = match.group("stem")
        start = int(match.group("number")) + 1
    else:
        start = 2

    counter = start
    while True:
        candidate = f"{stem} ({counter}){suffix}"
        if candidate not in existing and candidate not in names:
            return candidate
        counter += 1


def target_path_for(media: LogicalMedia, destination_dir: str | Path) -> Path:
    """Where a media item should be written inside a storage space.

    The name is derived from the original filename. Callers that need to
    avoid an existing file should use :func:`unique_filename` with the
    destination directory's contents.
    """
    destination = Path(destination_dir)
    name = sanitize_filename(media.original_filename or media.media_id)
    return destination / name


def archive_relative_path(media: LogicalMedia) -> Path:
    """The path of a media item inside the archive's Media directory.

    Files are grouped by type so the on-disk layout stays browsable even
    though tags are the primary organization mechanism.
    """
    if media.media_type is MediaType.IMAGE:
        folder = "Image"
    elif media.media_type is MediaType.VIDEO:
        folder = "Video"
    else:
        folder = "Unsupported"
    name = sanitize_filename(media.original_filename or media.media_id)
    return Path(folder) / name


def resolve_collision_in_directory(
    desired_name: str, directory: str | Path
) -> str:
    """Pick a free filename inside a real directory."""
    target = Path(directory)
    existing = {entry.name for entry in target.iterdir()} if target.is_dir() else set()
    return unique_filename(desired_name, existing_paths=existing)


def find_existing_collision(
    desired_name: str, directory: str | Path, media_id: str | None = None
) -> tuple[str, str] | None:
    """Report the file that a name would overwrite, if any.

    Returns ``(filename, existing_path)`` or ``None`` when there is no
    conflict.
    """
    target = Path(directory)
    if not target.is_dir():
        return None
    candidate = target / sanitize_filename(desired_name)
    if candidate.exists():
        return (candidate.name, str(candidate))
    return None
