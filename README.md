# PAM — Personal Archive Manager

Native desktop application for preserving, organizing, and retrieving a personal
archive of photographs and videos.

## Requirements

- Python 3.10+
- [PySide6](https://pypi.org/project/PySide6/) for the desktop UI
- [Pillow](https://pypi.org/project/Pillow/) for image processing
- [cryptography](https://pypi.org/project/cryptography/) for portable catalogue encryption

Optional external tools (installed with the system package manager):

- `exiftool` for image metadata extraction
- `ffprobe` / `ffmpeg` for video metadata and thumbnails
- `ddrescue` for optical-media imaging fallback
- `rclone` for cloud storage providers

## Installation

```fish
python -m venv venv
./venv/bin/python -m pip install -e .
```

## Running

```fish
./venv/bin/python -m pam
```

## Database

Migrations run automatically on startup. To run them manually:

```fish
./venv/bin/python -m pam.db.migrate
```

## Data locations

PAM follows the XDG Base Directory specification:

| Purpose | Location |
| --- | --- |
| Data (database) | `~/.local/share/pam/` |
| Configuration | `~/.config/pam/` |
| Cache (logs, thumbnails) | `~/.cache/pam/` |

Override the base directories with `XDG_DATA_HOME`, `XDG_CONFIG_HOME`, and
`XDG_CACHE_HOME`.

## Target platform

The primary target is Linux Mint with ext4. Development happens on Arch Linux;
the full workflow is tested on Linux Mint before releases.
