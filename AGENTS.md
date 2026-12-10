# PAM (Personal Archive Manager)
Desktop application for preserving and organizing personal photo/video archives with strong safety guarantees.

## Stack
- **Python 3.10+**: Mature ecosystem, good libraries for media/database/threading
- **PySide6**: Qt6 bindings for native desktop UI
- **SQLite**: Embedded database for metadata/state tracking
- **ExifTool**: Industry-standard metadata extraction
- **FFprobe**: Video metadata and frame extraction
- **Pillow**: Image processing and thumbnail generation
- **rclone**: Multi-provider cloud storage adapter
- **SHA-256**: Content hashing for integrity verification

## Structure
- `src/pam/db/`: Database schema, migrations, models
- `src/pam/config.py`: XDG paths and persisted settings
- `src/pam/logging_config.py`: Rotating structured logging setup
- `src/pam/storage/`: Local and cloud storage discovery, registration, device identity
- `src/pam/media/`: Content hashing, logical media records, duplicate detection
- `src/pam/replication/`: Copy operations, verification, replica state machine
- `src/pam/metadata/`: Base extraction + user overrides, extractor registry
- `src/pam/tags/`: Tag system, Boolean filtering, temporary groups
- `src/pam/search/`: Quick search and advanced queries
- `src/pam/ingestion/`: Directory and optical media workflows
- `src/pam/deletion/`: Eligibility calculation, safe deletion workflow
- `src/pam/jobs/`: Persistent jobs, priorities, checkpointing, crash recovery
- `src/pam/catalogue/`: Export generation, portable encrypted catalogues
- `src/pam/thumbnails/`: Lazy thumbnail generation with caching
- `src/pam/ui/`: PySide6 interface with six sections
- `tests/`: Integration tests covering full workflows

## Commands
- **Setup**: `python -m venv venv && ./venv/bin/python -m pip install -e .`
- **Run**: `./venv/bin/python -m pam`
- **Test**: `./venv/bin/pytest tests/`
- **Migrate**: `./venv/bin/python -m pam.db.migrate`

## Workflow
- **Planner** writes PLAN.md outlining implementation steps.
- **Builder** implements one step at a time, commits after each step completion.
- **Tester** writes integration tests in `tests/` and reports results in `tests/REPORT.md`.
- Never change decisions in PLAN.md without asking the user first.
- Target platform is Linux Mint with ext4; develop on Arch but test regularly on Mint.

## Project notes
- **Safety first**: Never delete source before two verified independent replicas exist. Partitions on same disk don't count as independent.
- **UTC internally, IST display**: Store all timestamps in UTC, convert to IST only for user display.
- **Conservative recovery**: After crash, verify filesystem state before resuming. Never assume interrupted operations completed.
- **Separate logical from physical**: One logical media item can have multiple physical replicas. Track them independently.
- **Base + override metadata**: Preserve original extracted metadata when user makes corrections.
- **Worker limit**: Default to ~70% of CPU threads for concurrency; this may need per-operation tuning.
- **Modular extractors**: ExifTool and FFprobe are external tools. Check availability, never auto-install.
- **Portable catalogue is v1**: Not deferred. Must have encrypted package with 128px WebP thumbnails.
- **XDG directories**: Use `~/.local/share/pam/` for data, `~/.config/pam/` for config, `~/.cache/pam/` for thumbnails.
- **Cloud is optional**: All local workflows must function without cloud providers configured.
- **Job priorities matter**: Critical = recovery, High = ingestion/replication/deletion, Normal = metadata/catalogue, Low = thumbnails/indexing.
