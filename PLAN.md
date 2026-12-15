# Goal
Build PAM, a native desktop application for preserving, organizing, and managing personal photo/video archives with strong safety guarantees around replication, verification, and deletion.

# Decisions
- **Stack**: Python + PySide6 + SQLite. Why: Mature ecosystem, rapid development, all needed libraries available for modular monolith.
- **Job recovery**: Conservative with verification. Why: Always verify filesystem state before resuming; slower restart but guaranteed safety fits PAM's safety-first principle.
- **Portable catalogue encryption**: Password-based AES-256. Why: Industry standard, widely supported, reasonable security expectations.
- **Architecture**: Modular monolith. Why: Clear module responsibilities without distributed complexity for v1.
- **Storage model**: Whole-file replication. Why: Simpler than HDFS-style blocks; tracks logical media identity separately from physical replicas.
- **Time handling**: UTC internally, IST display. Why: Standard practice for data storage with localized presentation.
- **Development environment**: Arch Linux with testing for Linux Mint target. Why: Develop where you are, test where users are. (assumed)
- **Metadata extractors**: ExifTool for general metadata, FFprobe for video. Why: Industry-standard tools with comprehensive format support. (assumed)
- **Image processing**: Pillow for thumbnails and basic operations. Why: Pure Python, good PIL compatibility, sufficient for v1 needs. (assumed)
- **Content hashing**: SHA-256. Why: Strong integrity verification, widely supported, good performance. (assumed)
- **Cloud integration**: rclone as adapter layer. Why: Supports 40+ providers, handles auth/sync/limits. (assumed)
- **Optical recovery**: ddrescue for imaging fallback. Why: Industry-standard recovery tool for damaged media. (assumed)
- **Worker concurrency**: Thread pool at ~70% of CPU threads. Why: Balance throughput with desktop responsiveness. (assumed)

# Steps

- [x] Step 1: Project foundation and database schema
  - Files: `pyproject.toml`, `src/pam/__init__.py`, `src/pam/db/__init__.py`, `src/pam/db/schema.py`, `src/pam/db/migrations/001_initial.sql`, `src/pam/config.py`, `src/pam/logging_config.py`
  - Do: Set up Python project with PySide6 and SQLite dependencies. Define database schema for logical media items, physical replicas, storage spaces, metadata base and overrides, tags, tag groups, jobs with checkpoint data, and minimal tombstones. Implement migration system. Configure application data directories following XDG Base Directory spec for Linux. Set up structured logging with rotation.
  - Done when: `python -m pip install -e .` succeeds, database migrations create all tables, application can initialize config in XDG-compliant paths, and logging writes to configured location.
  - Tag: [builder]

- [x] Step 2: Storage space registration and identity
  - Files: `src/pam/storage/__init__.py`, `src/pam/storage/local.py`, `src/pam/storage/models.py`, `src/pam/storage/discovery.py`
  - Do: Implement storage space discovery using filesystem UUID and device identification. Distinguish physical devices from partitions. Register storage spaces with stable identity across mount path changes. Track capacity, availability, and selection state. Provide interface to list detected storage and add or skip registration. Never automatically format disks.
  - Done when: Can detect available storage devices, register them with stable UUIDs, distinguish partitions on same physical disk, and persist registration state to database.
  - Tag: [builder]

- [x] Step 3: Content hashing and logical media identity
  - Files: `src/pam/media/__init__.py`, `src/pam/media/hasher.py`, `src/pam/media/models.py`, `src/pam/media/repository.py`
  - Do: Implement SHA-256 content hashing with progress tracking. Create logical media item records with stable media IDs. Detect duplicate content and treat as one logical item. Store original source reference. Handle filename collisions with numeric suffixes while preserving media ID stability.
  - Done when: Can hash a file to get SHA-256 checksum, create logical media record, detect when same content hash exists, and generate collision-safe filenames.
  - Tag: [builder]

- [x] Step 4: Physical replica tracking and verification
  - Files: `src/pam/replication/__init__.py`, `src/pam/replication/models.py`, `src/pam/replication/verifier.py`, `src/pam/replication/state_machine.py`
  - Do: Track physical replica state machine with states for planned, copying, copied-unverified, verified, missing, corrupted, and failed. Implement verification by re-hashing and comparing to logical media hash. Track which storage space holds which replica. Never count unavailable or unverified replicas as healthy. Implement independence calculation distinguishing physical disks from partitions.
  - Done when: Can create replica records, transition through states safely, verify a copied file matches its hash, mark replicas missing when storage unavailable, and correctly calculate two independent verified copies.
  - Tag: [builder]

- [x] Step 5: Metadata extraction with ExifTool and FFprobe
  - Files: `src/pam/metadata/__init__.py`, `src/pam/metadata/extractors/__init__.py`, `src/pam/metadata/extractors/exiftool.py`, `src/pam/metadata/extractors/ffprobe.py`, `src/pam/metadata/models.py`, `src/pam/metadata/registry.py`
  - Do: Create modular extractor registry. Implement ExifTool wrapper for image metadata extraction including EXIF, IPTC, XMP. Implement FFprobe wrapper for video metadata including duration, codec, resolution, creation time. Store extracted metadata as base layer. Check extractor availability and report when missing. Allow enabling and disabling extractors.
  - Done when: Can extract metadata from JPEG and MP4 files, store base metadata in database, detect when ExifTool or FFprobe is unavailable, and re-extract metadata on demand.
  - Tag: [builder]

- [x] Step 6: Metadata override layer and user corrections
  - Files: `src/pam/metadata/overrides.py`, `src/pam/metadata/merge.py`
  - Do: Implement user metadata override layer separate from base extracted metadata. When user edits a field, store override without destroying original extraction. Implement merge logic that presents override when present, falls back to base otherwise. Preserve both layers for every metadata field.
  - Done when: Can store user override for any metadata field, retrieve effective metadata respecting overrides, and preserve original extracted value when override exists.
  - Tag: [builder]

- [x] Step 7: Job system with persistent state and checkpoints
  - Files: `src/pam/jobs/__init__.py`, `src/pam/jobs/models.py`, `src/pam/jobs/scheduler.py`, `src/pam/jobs/worker.py`, `src/pam/jobs/checkpoint.py`
  - Do: Implement persistent job system with parent and child jobs. Store job config as stable intent and checkpoint data as mutable progress. Support four priority levels from spec with Critical highest, High for ingestion/replication/deletion, Normal for metadata/catalogue, Low for thumbnails/indexing. Implement thread pool worker with device-dependent limit at approximately 70 percent of available CPU threads. Track job states, progress, logs, and events. Store timestamps in UTC.
  - Done when: Can create parent job with child jobs, schedule by priority, execute with worker pool respecting thread limit, checkpoint progress, and query job state from database.
  - Tag: [builder]

- [x] Step 8: Safe job resumption and crash recovery
  - Files: `src/pam/jobs/recovery.py`, `src/pam/jobs/reconciliation.py`
  - Do: Implement conservative crash recovery that verifies filesystem state before resuming. On application restart, reconcile persistent job state with actual storage state. Resume only operations proven safe by checking physical file existence and verification status. Never assume in-progress copy completed. Mark interrupted destructive operations for manual review. Report reconciliation results explicitly.
  - Done when: After simulated crash during copy operation, restart correctly reconciles state, resumes safe operations, marks unsafe operations for review, and does not claim false success.
  - Tag: [builder]

- [x] Step 9: Directory and removable media ingestion workflow
  - Files: `src/pam/ingestion/__init__.py`, `src/pam/ingestion/discovery.py`, `src/pam/ingestion/workflow.py`, `src/pam/ingestion/models.py`
  - Do: Implement ingestion workflow that discovers candidate media files from selected directory or removable device. Extract metadata during discovery. Present per-item inclusion states for Accept, Skip, Pending. Support bulk Accept and Skip operations. Skipped items remain at source and are never deletion candidates. Track original source path for every accepted item. Create ingestion jobs for accepted items.
  - Done when: Can select directory, discover photo and video files, extract metadata for review, set per-item inclusion states, apply bulk decisions, and create ingestion jobs only for accepted items.
  - Tag: [builder]

- [x] Step 10: Local replication to selected storage spaces
  - Files: `src/pam/replication/local.py`, `src/pam/replication/copier.py`
  - Do: Implement local file replication to all selected storage spaces. Copy accepted ingestion items to each registered and selected local storage. Create replica records in planned state before copy, transition to copying during operation, to copied-unverified after successful copy. Verify each replica by re-hashing. Transition to verified only after hash match. Track copy failures and mark replicas failed on error.
  - Done when: Can replicate a media file to two registered local storage spaces, verify both copies, and correctly track replica state through the full lifecycle.
  - Tag: [builder]

- [x] Step 11: Deletion eligibility and source deletion workflow
  - Files: `src/pam/deletion/__init__.py`, `src/pam/deletion/eligibility.py`, `src/pam/deletion/workflow.py`
  - Do: Implement deletion eligibility calculation requiring exactly two verified independent copies. Independence means separate physical disks or one local disk plus verified cloud. Never count partitions on same disk as independent. Never count unverified or unavailable replicas. After ingestion and replication complete, present deletion candidates separately for explicit user confirmation. Execute deletion only after confirmation. Skipped ingestion items never become candidates. Create minimal tombstone record on deletion with media ID, deletion timestamp, and reason.
  - Done when: Can calculate eligibility correctly rejecting same-disk partitions and unverified copies, present candidate list after successful replication, delete source only after user confirmation, and create tombstone record.
  - Tag: [builder]

- [x] Step 12: Missing replica detection and reconnection reconciliation
  - Files: `src/pam/replication/reconciliation.py`, `src/pam/deletion/reconnect.py`
  - Do: Implement storage reconciliation that detects when a device becomes unavailable and marks its replicas as missing not verified. When storage reconnects, scan for previously missing replicas and verify them. After reconnect verification, re-calculate deletion eligibility. Present one Yes or No confirmation for reconnect-triggered deletion batch rather than per-file prompts.
  - Done when: Disconnecting a storage device marks its replicas missing, reconnecting rescans and verifies, and user receives single confirmation prompt for newly eligible deletions.
  - Tag: [builder]

- [x] Step 13: Corruption detection, isolation, and recovery
  - Files: `src/pam/integrity/__init__.py`, `src/pam/integrity/scanner.py`, `src/pam/replication/recovery.py`
  - Do: Implement integrity scanning that re-verifies replica hashes. When hash mismatch detected, mark replica corrupted and isolate from use. Never count corrupted replica toward deletion eligibility or present it as healthy. Provide recovery workflow that identifies media with corrupted or missing replicas and re-copies from verified replica to restore two independent verified copies. Require explicit confirmation for recovery operations.
  - Done when: Integrity scan detects corrupted replica by hash mismatch, marks it corrupted, recalculates deletion eligibility correctly excluding it, and recovery workflow can restore missing replica from healthy source.
  - Tag: [builder]

- [x] Step 14: Tag system with IDs, autocomplete, and manual assignment
  - Files: `src/pam/tags/__init__.py`, `src/pam/tags/models.py`, `src/pam/tags/repository.py`, `src/pam/tags/autocomplete.py`
  - Do: Implement tag system with stable tag IDs and tag names. Store tag assignments linking media ID to tag ID. Implement autocomplete for tag names during input. Validate to prevent duplicate tag names. Support manual tag assignment to single or multiple selected media items. Store family and friends grouping with that exact wording.
  - Done when: Can create tags with stable IDs, assign tags to media items, get autocomplete suggestions while typing, prevent duplicate tag names, and assign tags to multiple items in bulk.
  - Tag: [builder]

- [x] Step 15: Automatic tag suggestions
  - Files: `src/pam/tags/suggestions.py`, `src/pam/metadata/analyzers.py`
  - Do: Implement automatic tag suggestion based on extracted metadata. Suggest tags from location metadata, date-based patterns like year or season, file type, camera model, or other relevant metadata fields. Present suggestions to user for review. User can accept, reject, or modify suggested tags. Store accepted suggestions as normal tag assignments.
  - Done when: Can analyze media metadata to generate tag suggestions, present suggestions to user, and store accepted suggestions as tag assignments.
  - Tag: [builder]

- [x] Step 16: Boolean tag filtering with AND and OR
  - Files: `src/pam/tags/filtering.py`, `src/pam/tags/query.py`
  - Do: Implement tag filtering that supports both AND intersection and OR union operations. User can select multiple tags and choose whether all must match or any can match. Translate filter into SQL query that efficiently returns matching media items. Display result count before executing filter.
  - Done when: Can filter archive by multiple tags with AND requiring all tags present and OR requiring at least one tag present, and results match expected set logic.
  - Tag: [builder]

- [x] Step 17: Temporary tag groups with history and pinning
  - Files: `src/pam/tags/groups.py`, `src/pam/tags/expressions.py`, `src/pam/tags/history.py`
  - Do: Implement temporary tag groups that represent union and intersection combinations. Store group expressions as structured data. Groups can be temporary and reusable. Maintain history of used group expressions. Allow pinning frequently used groups. Before deleting a tag, check for dependent groups and prompt user about impact. Never silently rewrite group expressions when constituent tag is deleted.
  - Done when: Can create temporary tag group with AND or OR logic, group appears in history, can pin group for reuse, and tag deletion checks dependencies and prompts user before proceeding.
  - Tag: [builder]

- [x] Step 18: Thumbnail generation with Pillow
  - Files: `src/pam/thumbnails/__init__.py`, `src/pam/thumbnails/generator.py`, `src/pam/thumbnails/cache.py`
  - Do: Implement thumbnail generation using Pillow for images and FFmpeg for video first-frame extraction. Generate 128 pixel thumbnails for portable catalogue and larger adaptive thumbnails for archive browsing. Store thumbnails in XDG cache directory. Implement lazy generation so thumbnails are created on demand. Queue thumbnail jobs at Low priority. Cache thumbnails by media ID and size.
  - Done when: Can generate 128px thumbnail for JPEG image, extract video first frame and generate thumbnail, cache results keyed by media ID, and lazy-load thumbnails during archive browsing.
  - Tag: [builder]

- [x] Step 19: Archive browsing UI with lazy loading
  - Files: `src/pam/ui/__init__.py`, `src/pam/ui/main_window.py`, `src/pam/ui/archive/__init__.py`, `src/pam/ui/archive/browser.py`, `src/pam/ui/archive/thumbnail_grid.py`, `src/pam/ui/archive/preview_panel.py`
  - Do: Implement Archive section UI with PySide6. Show thumbnail grid with lazy loading using virtual scrolling. Built-in Image and Video classification filters. Single-selection shows preview panel on right with media preview and metadata. Multi-selection shows bulk actions panel instead of preview. No selection hides right panel. Display effective metadata respecting user overrides.
  - Done when: Archive section displays thumbnail grid, scrolling loads thumbnails lazily, selecting one item shows preview with metadata on right, selecting multiple items shows bulk panel, deselecting hides right panel.
  - Tag: [builder]

- [x] Step 20: Configurable quick search
  - Files: `src/pam/ui/archive/quick_search.py`, `src/pam/search/__init__.py`, `src/pam/search/quick.py`, `src/pam/settings/search_fields.py`
  - Do: Implement quick search text input in Archive section that searches across configurable metadata fields. Settings panel allows user to select which metadata fields participate in quick search. Search executes text match across selected fields and updates thumbnail grid with results. Search is general text-oriented not image-specific.
  - Done when: Quick search input filters archive by text match, results appear in thumbnail grid, and settings panel allows selecting which metadata fields are searchable.
  - Tag: [builder]

- [x] Step 21: Advanced Search panel with ranges and Boolean logic
  - Files: `src/pam/ui/search/__init__.py`, `src/pam/ui/search/panel.py`, `src/pam/ui/search/query_builder.py`, `src/pam/search/advanced.py`
  - Do: Implement dedicated Search section with image-focused advanced query builder. Support tag Boolean logic using tag groups. Support range queries for date, file size, resolution, and duration. Build complex queries combining multiple criteria. Display results in thumbnail grid matching Archive section layout. Query can be saved as reusable filter.
  - Done when: Search section provides query builder with tag logic and ranges, executes complex queries combining multiple criteria, and displays results in thumbnail grid.
  - Tag: [builder]

- [x] Step 22: Ingestion UI with per-item inclusion states
  - Files: `src/pam/ui/ingestion/__init__.py`, `src/pam/ui/ingestion/panel.py`, `src/pam/ui/ingestion/source_selector.py`, `src/pam/ui/ingestion/review_grid.py`
  - Do: Implement Ingestion section UI for selecting directory or removable media source. After source selection, discover and display candidate media with extracted metadata preview. Each item shows inclusion state as Accept, Skip, or Pending with visual indicator. Provide bulk Accept and Skip buttons. Show item count by state. Allow filtering to view only skipped items for reconsideration. Confirm button creates ingestion jobs only for accepted items.
  - Done when: Can select directory, see discovered files with metadata, change per-item inclusion state, apply bulk decisions, filter view by state, and start ingestion for accepted items only.
  - Tag: [builder]

- [x] Step 23: Optical media ingestion with imaging fallback
  - Files: `src/pam/ingestion/optical.py`, `src/pam/ingestion/imaging.py`, `src/pam/ui/ingestion/optical_panel.py`
  - Do: Implement optical media detection and ingestion workflow. Attempt direct file extraction from CD or DVD first. If direct extraction fails or produces errors, fall back to disk imaging using ddrescue. Present imaging progress and recovery statistics. After successful imaging, extract files from image. Track which files came from direct extraction versus image recovery. Present recovery results and unreadable portions to user.
  - Done when: Can detect optical media, attempt direct extraction, fall back to ddrescue imaging on failure, extract files from created image, and report recovery success and failures.
  - Tag: [builder]

- [x] Step 24: Metadata extractor management UI
  - Files: `src/pam/ui/ingestion/extractors_panel.py`, `src/pam/metadata/installation.py`
  - Do: Implement extractor management interface showing available extractors with enabled state and availability status. User can enable or disable extractors. When extractor is unavailable, show installation hint with package name. Provide re-extract button that re-runs metadata extraction for selected media using currently enabled extractors. Never automatically install system packages.
  - Done when: Extractor panel shows ExifTool and FFprobe with enabled and availability status, user can toggle enabled state, unavailable extractors show installation hint, and re-extract runs for selected items.
  - Tag: [builder]

- [x] Step 25: Storage management UI
  - Files: `src/pam/ui/storage/__init__.py`, `src/pam/ui/storage/panel.py`, `src/pam/ui/storage/discovery_view.py`, `src/pam/ui/storage/replica_view.py`
  - Do: Implement Storage section that discovers available storage when user enters this section not continuously. Display detected devices and partitions with capacity and physical device grouping. User can register or skip each detected storage. Show registered storage spaces with selection state, capacity, and replica count. Display per-storage replica list with verification status. Provide scan button to refresh storage discovery and replica verification.
  - Done when: Entering Storage section discovers available devices, user can register or skip detected storage, registered storage shows replica counts and states, and scan button refreshes discovery and verification.
  - Tag: [builder]

- [x] Step 26: Cloud provider integration with rclone
  - Files: `src/pam/storage/cloud/__init__.py`, `src/pam/storage/cloud/rclone_adapter.py`, `src/pam/storage/cloud/provider_registry.py`, `src/pam/storage/cloud/bandwidth.py`
  - Do: Implement cloud storage adapter using rclone. Support multiple provider types through rclone config. Display available storage and capacity where provider exposes it. Track provider-specific upload and download bandwidth limits. Track per-provider concurrency limits. Implement inventory showing which media exists at which provider. Support automatic upload when configured. Cloud storage is optional and not required for basic operation. Provider must be verified before its copies count toward deletion eligibility.
  - Done when: Can configure rclone provider, list remote files for inventory, upload media with bandwidth and concurrency limits respected, track cloud replicas separately, and verify cloud provider before counting copies.
  - Tag: [builder]

- [x] Step 27: Global internet bandwidth management
  - Files: `src/pam/jobs/bandwidth.py`, `src/pam/settings/bandwidth.py`, `src/pam/ui/settings/bandwidth_panel.py`
  - Do: Implement adaptive global internet bandwidth budget with manual override. All cloud operations respect global cap. Allocate budget portions to active providers. Support dynamic borrowing where idle provider allocation is available to active providers while respecting global cap. Monitor actual bandwidth usage. Provide settings UI for manual bandwidth limit and per-provider allocation preferences.
  - Done when: Multiple cloud uploads respect global bandwidth cap, manual override works, idle provider allocation is borrowed by active providers, and settings allow configuring limits.
  - Tag: [builder]

- [x] Step 28: Deletion UI and confirmation workflow
  - Files: `src/pam/ui/deletion/__init__.py`, `src/pam/ui/deletion/panel.py`, `src/pam/ui/deletion/candidates_view.py`, `src/pam/ui/deletion/confirmation_dialog.py`
  - Do: Implement Deletion section showing pending deletion candidates with source path, replica count, and verification status. After ingestion and replication jobs complete, eligible items appear in candidates list. User reviews candidates and explicitly confirms deletion. Single Yes or No dialog for reconnect-triggered batch. Display deletion results with explicit success or failure per item. Show tombstone records for completed deletions.
  - Done when: Deletion section lists candidates after replication, user confirms deletion batch, deletion executes only after confirmation, results show explicit success or failure, and tombstones are visible.
  - Tag: [builder]

- [x] Step 29: Recovery workflow UI
  - Files: `src/pam/ui/deletion/recovery_panel.py`, `src/pam/replication/recovery_workflow.py`
  - Do: Implement recovery interface for media with missing or corrupted replicas. Display affected media with current replica status and available verified sources. User selects media for recovery and confirms operation. Recovery creates jobs to re-copy from verified replica to restore two independent verified copies. Track recovery job progress and report results. Never silently treat corrupted content as healthy during recovery.
  - Done when: Recovery panel shows media with insufficient verified replicas, user selects items and confirms recovery, recovery jobs execute and report results, and restored replicas are verified before counting as healthy.
  - Tag: [builder]

- [x] Step 30: Catalogue generation workflow
  - Files: `src/pam/catalogue/__init__.py`, `src/pam/catalogue/generator.py`, `src/pam/ui/catalogue/panel.py`, `src/pam/ui/catalogue/filter_view.py`
  - Do: Implement Catalogue section UI with filter interface matching Archive section. User applies filters to select media subset. Generate Catalogue button creates catalogue export containing filtered media metadata and 128px WebP thumbnails. Export catalogue as structured format with metadata and thumbnail files. Track catalogue generation as Normal priority job. Report generation results.
  - Done when: Catalogue section allows filtering media, generate button creates catalogue with metadata and 128px WebP thumbnails for filtered items, and generation progress is tracked as job.
  - Tag: [builder]

- [x] Step 31: Portable catalogue with password-based AES-256 encryption
  - Files: `src/pam/catalogue/portable.py`, `src/pam/catalogue/encryption.py`, `src/pam/catalogue/viewer.py`, `src/pam/ui/catalogue/portable_panel.py`
  - Do: Implement portable catalogue package as encrypted archive. Use password-based AES-256 encryption with PBKDF2 key derivation. Package contains 128px WebP thumbnails and media metadata. Single password unlock per session by default. Implement portable catalogue viewer that unlocks with password and displays contained media with thumbnails and metadata independently of main PAM installation. Never include original full-resolution media in portable catalogue.
  - Done when: Can generate encrypted portable catalogue package with password, package contains thumbnails and metadata, viewer unlocks package with password once per session, and viewer displays catalogue content independently.
  - Tag: [builder]

- [x] Step 32: Settings panel with centralized persistence
  - Files: `src/pam/settings/__init__.py`, `src/pam/settings/models.py`, `src/pam/settings/persistence.py`, `src/pam/ui/settings/__init__.py`, `src/pam/ui/settings/appearance.py`, `src/pam/ui/settings/notifications.py`, `src/pam/ui/settings/batch.py`
  - Do: Implement centralized settings system stored in XDG config location. Settings include Appearance set to System, Thumbnail grid density set to Adaptive, Desktop notifications for Important notifications only, Batch completion shows Summary. Quick search fields configurable. Worker thread limit configurable with 70 percent default. Settings persist immediately on change. Provide Settings UI accessible from all sections.
  - Done when: Settings panel shows all configured options with correct defaults, changes persist immediately to config file, and settings are loaded on application start.
  - Tag: [builder]

- [x] Step 33: Main window navigation and section routing
  - Files: `src/pam/ui/main_window_navigation.py`, `src/pam/ui/routing.py`
  - Do: Implement main application window with six navigation sections in specified order: Archive, Search, Ingestion, Deletion, Catalogue, Storage. Navigation shows current section with visual indicator. Each section loads its UI on selection. Navigation persists last active section across restarts. Application starts on Archive section by default on first launch.
  - Done when: Main window shows six navigation items in correct order, clicking navigation loads corresponding section UI, current section is visually indicated, and last section is restored on restart.
  - Tag: [builder]

- [x] Step 34: Job progress and log visibility
  - Files: `src/pam/ui/jobs/__init__.py`, `src/pam/ui/jobs/panel.py`, `src/pam/ui/jobs/progress_view.py`, `src/pam/ui/jobs/log_view.py`
  - Do: Implement job monitoring UI accessible from all sections. Display active, pending, and completed jobs with priority, progress, and status. Show parent jobs with expandable child jobs. Display job logs and events. Provide pause button for jobs that support safe pause. Provide cancel button with confirmation for jobs in progress. Display timestamps in IST converted from UTC storage. Auto-refresh job list while jobs are active.
  - Done when: Job panel shows all jobs organized by parent-child relationships, displays progress and status, logs are visible, pause and cancel work where supported, and timestamps display in IST.
  - Tag: [builder]

- [ ] Step 35: Desktop notifications for important events
  - Files: `src/pam/ui/notifications.py`, `src/pam/jobs/events.py`
  - Do: Implement desktop notification system using platform notification API. Show notifications only for important events matching settings. Important events include job completion for High and Critical priority jobs, corruption detection, deletion completion, recovery results, and errors requiring user attention. Notifications include action buttons to open relevant section. Respect settings notification preference.
  - Done when: Important job completions show desktop notifications, notifications have action buttons opening relevant UI, and settings control whether notifications appear.
  - Tag: [builder]

- [ ] Step 36: Application packaging and Linux Mint testing environment
  - Files: `README.md`, `docs/installation.md`, `scripts/package.sh`, `Dockerfile.test`, `.github/workflows/test.yml`
  - Do: Document installation requirements including Python version, PySide6, ExifTool, FFprobe, and optional ddrescue. Create packaging script for distribution. Set up Linux Mint testing environment using Docker or VM. Document XDG directory paths used by application. Test full workflow on Linux Mint including storage discovery, ingestion, replication, and deletion. Document known issues with ext4 filesystem assumptions.
  - Done when: README documents all dependencies, installation instructions are clear, Linux Mint test environment is available, and core workflows have been tested on target platform.
  - Tag: [builder]

- [ ] Step 37: Integration testing and acceptance validation
  - Files: `tests/integration/test_ingestion_to_deletion.py`, `tests/integration/test_replication.py`, `tests/integration/test_corruption_recovery.py`, `tests/integration/test_portable_catalogue.py`, `tests/REPORT.md`
  - Do: Write integration tests covering full user workflows from specification acceptance criteria. Test archive and metadata workflow, tags and search, storage and replication with independence calculation, deletion with two-copy rule enforcement, ingestion including optical media, job persistence and crash recovery, corruption detection and recovery, portable catalogue generation and encryption. Document test results and known limitations in test report. Verify all v1 requirements are met.
  - Done when: Integration tests pass on Linux Mint environment, test report documents results, all v1 acceptance criteria are validated, and known issues are documented.
  - Tag: [builder]

# Risks
- **Storage device identification stability across reboots**: UUID-based identification should be stable but test across different device types and mount scenarios. Mitigation: implement fallback identification mechanisms and test thoroughly.
- **Thread pool at 70% may still impact desktop responsiveness during heavy I/O**: Worker limit may need tuning per operation type. Mitigation: start with conservative limit, add per-operation limits if needed, test on target hardware.
- **Crash during deletion could lose tombstone record**: Deletion must write tombstone before removing file. Mitigation: use transaction for tombstone creation and deletion operation, verify tombstone persisted before proceeding.
- **Large archives may hit SQLite performance limits**: Thumbnail grid with tens of thousands of items could be slow. Mitigation: implement pagination, optimize indexes, test with realistic data volumes, consider SQLite WAL mode.
- **Cloud provider API changes could break rclone integration**: Relying on external tool means external API risk. Mitigation: version-pin rclone, test with major providers, document provider-specific limitations.
- **Password-based encryption is only as strong as user password**: Weak passwords make portable catalogue vulnerable. Mitigation: enforce minimum password requirements, show password strength indicator, document security expectations.
- **Optical media imaging with ddrescue may be very slow**: Damaged discs can take hours to image. Mitigation: show detailed progress and ETA, allow cancel with partial results kept, document expected imaging times.
- **Development on Arch testing on Mint may miss environment-specific issues**: Different package versions and configurations. Mitigation: regular testing on Mint VM, document environment assumptions, CI testing on Mint.
