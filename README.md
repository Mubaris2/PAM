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

The window opens on the Archive section. The Deletion, Catalogue and Storage
sections are visible but disabled — they are not implemented yet.

Quick search is available in the Archive section: type in the search box to
filter the grid by text. The fields it searches are configurable via the
**Search fields…** button, and the choice is remembered in
`~/.config/pam/search_fields.json`. The file's own name is always searched.

The **Search** section is the advanced, image-focused search: a tag condition
with Boolean logic, ranges over date, file size, resolution and duration, and
queries that can be saved for reuse. Every criterion is combined with AND, and
the query is shown as a sentence before you run it.

The **Ingestion** section is where photos are added: choose a directory or a
removable device, review what was found, and mark each item Accept, Skip or
Pending. Only the accepted items become jobs — a skipped file stays exactly
where it is, and a pending item is never acted on.

The **Optical disc** tab reads a CD or DVD. A healthy disc is copied
directly; a damaged one is imaged with `ddrescue` and the files are taken
out of the image instead. The panel keeps the two apart, so you can see
which photos were rescued and which parts of the disc could not be read.
PAM never installs `ddrescue` by itself — if it is missing, the panel says
so.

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
| Settings (quick search fields) | `~/.config/pam/search_fields.json` |

The thumbnail cache is disposable: thumbnails can always be regenerated from the
media, so deleting the directory costs nothing but time. Settings are
deliberately not in the database, so rebuilding the database does not cost you
your preferences.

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
