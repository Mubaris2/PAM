# PAM — Personal Archive Manager

Native desktop application for preserving, organizing, and retrieving a personal
archive of photographs and videos.

## Requirements

- Python 3.10+
- [PySide6](https://pypi.org/project/PySide6/) for the desktop UI
- [Pillow](https://pypi.org/project/Pillow/) for image processing
- [cryptography](https://pypi.org/project/cryptography/) for portable catalogue encryption

Optional external tools (installed with the system package manager — PAM never
installs them itself, it only detects them and reports what is missing):

- `exiftool` for image metadata extraction
- `ffprobe` / `ffmpeg` for video metadata and thumbnails
- `ddrescue` for optical-media imaging fallback
- `rclone` for cloud storage providers

## Installation

```fish
python -m venv venv
./venv/bin/python -m pip install -e .
```

For the test suite:

```fish
./venv/bin/python -m pip install -e ".[dev]"
```

## Running

```fish
./venv/bin/python -m pam          # prepare the database (headless)
./venv/bin/pam-gui                # open the application window
```

The window opens on the Archive section. The other five navigation sections are
visible but disabled — they are not implemented yet.

## Documentation

| Document | Purpose |
| --- | --- |
| [docs/STATUS_AND_LAUNCH_CHECKLIST.md](docs/STATUS_AND_LAUNCH_CHECKLIST.md) | What is built, what is missing, and what to check before launching |
| `PAM_Consolidated_Specification.md` | The source of truth |
| `PLAN.md` | The implementation steps and their status |
| `Learning.md` | Why each step was built the way it was |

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
| Thumbnails | `~/.cache/pam/thumbnails/` |

The thumbnail cache is disposable: thumbnails can always be regenerated from the
media, so deleting the directory costs nothing but time.

Override the base directories with `XDG_DATA_HOME`, `XDG_CONFIG_HOME`, and
`XDG_CACHE_HOME`.

## Target platform

The primary target is Linux Mint with ext4. Development happens on Arch Linux;
the full workflow is tested on Linux Mint before releases.

## Testing

```fish
./venv/bin/pytest tests/ -q                          # unit and integration tests
bash tests/target_validate.sh                        # hardware acceptance gate
```

The UI tests run headless via Qt's `offscreen` platform, so no display is
needed. `tests/target_validate.sh` creates its own throwaway XDG tree and never
touches your real `~/.local/share/pam`; its results land in
`tests/target-report/`.
