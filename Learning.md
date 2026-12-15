# What we are building

PAM (Personal Archive Manager) is a desktop application for people who have years of photos and videos scattered across old computers, external drives, USB sticks, and CDs. Instead of organizing files into complicated folder structures, PAM uses tags and metadata to help you find what you need. The app makes sure your memories are safely copied to multiple places before it ever deletes the original, and it always verifies the copies actually worked.

You see a thumbnail grid of your media, can search by tags or dates, and the app handles the complicated work of tracking which files are stored where and whether they're safe to delete.

# How it works

PAM separates three concepts:
- **Logical media**: the photo or video itself, identified by its content
- **Physical replicas**: actual file copies on different storage devices
- **Storage spaces**: the hard drives, cloud accounts, or other places that hold replicas

The database tracks metadata, tags, relationships, and job state. Physical files stay as normal files on your storage devices.

**Main parts:**
- `src/pam/db/`: Database schema, migrations, and models for media, replicas, storage, metadata, tags, jobs
- `src/pam/storage/`: Detects and registers local storage spaces and cloud providers, tracks physical device identity
- `src/pam/media/`: Hashes files with SHA-256, creates logical media records, detects duplicates
- `src/pam/replication/`: Copies files, verifies copies match original hash, tracks replica states
- `src/pam/metadata/`: Extracts metadata with ExifTool and FFprobe, stores base metadata plus user overrides
- `src/pam/tags/`: Tag creation, assignment, autocomplete, Boolean filtering, temporary groups
- `src/pam/search/`: Quick text search and advanced image-focused queries
- `src/pam/ingestion/`: Discovers media from directories and optical discs, presents items for acceptance
- `src/pam/deletion/`: Calculates when two independent verified copies exist, manages safe deletion workflow
- `src/pam/jobs/`: Persistent job system with priorities, checkpointing, crash recovery
- `src/pam/catalogue/`: Generates exports with thumbnails, creates encrypted portable catalogues
- `src/pam/thumbnails/`: Lazy thumbnail generation with Pillow and FFmpeg
- `src/pam/ui/`: PySide6 desktop interface with six main sections

# Concepts you need

## Content-addressable storage
- What it is: Files are identified by their content hash (SHA-256), not just their filename
- Why this project needs it: Two identical photos from different sources are recognized as one logical item with multiple physical copies, preventing waste and confusion
- Where it shows up: `src/pam/media/hasher.py`, duplicate detection in ingestion workflow

## Replica state machine
- What it is: Each physical copy moves through states like planned, copying, copied-but-unverified, verified, missing, corrupted
- Why this project needs it: PAM must distinguish between "we started copying" and "we verified the copy worked" because only verified copies count toward the two-copy safety rule
- Where it shows up: `src/pam/replication/state_machine.py`, deletion eligibility calculation

## Two-phase metadata with overrides
- What it is: Original extracted metadata is preserved in a base layer, user corrections go in an override layer
- Why this project needs it: When you fix a wrong date, PAM shows your correction but keeps the original extraction so you can re-extract or audit later
- Where it shows up: `src/pam/metadata/models.py`, `src/pam/metadata/merge.py`

## Job checkpointing for crash recovery
- What it is: Long operations save progress periodically so they can resume safely after crashes
- Why this project needs it: Copying 50 GB should not restart from zero if the app crashes after 40 GB, but destructive operations must verify filesystem state before resuming
- Where it shows up: `src/pam/jobs/checkpoint.py`, `src/pam/jobs/recovery.py`

## Physical independence calculation
- What it is: PAM distinguishes separate physical hard drives from multiple partitions on one drive
- Why this project needs it: Two copies on two partitions of the same drive are not safe against drive failure, so they don't satisfy the two-copy deletion rule
- Where it shows up: `src/pam/storage/discovery.py`, deletion eligibility logic

## XDG Base Directory Specification
- What it is: Linux standard for where apps store data (`~/.local/share`), config (`~/.config`), and cache (`~/.cache`)
- Why this project needs it: Well-behaved Linux apps follow this standard so users can back up, clean, or migrate data predictably
- Where it shows up: `src/pam/config.py`, application initialization

## Modular extractor registry
- What it is: Metadata extractors (ExifTool, FFprobe) are plugins that can be enabled, disabled, or added without changing core code
- Why this project needs it: Different users have different tools installed, and future extractors can be added without rewriting the system
- Where it shows up: `src/pam/metadata/registry.py`, extractor management UI

## Priority-based job scheduling
- What it is: Jobs have priority levels (Critical, High, Normal, Low) and higher priority work gets resources first
- Why this project needs it: Corruption recovery must not wait behind thumbnail generation, but thumbnail generation can be deprioritized during ingestion
- Where it shows up: `src/pam/jobs/scheduler.py`, worker thread allocation

## Lazy loading with virtual scrolling
- What it is: UI only renders visible thumbnails and loads more as you scroll
- Why this project needs it: Rendering 10,000 thumbnails at once would freeze the interface and waste memory
- Where it shows up: `src/pam/ui/archive/thumbnail_grid.py`

## Tag groups as search expressions
- What it is: Temporary combinations like "(family OR friends) AND vacation" that can be reused and pinned
- Why this project needs it: Complex searches should not require rebuilding from scratch every time, and deleting a constituent tag must prompt about dependent groups
- Where it shows up: `src/pam/tags/groups.py`, `src/pam/tags/expressions.py`

# Step by step: what you will learn

## Step 1: Project foundation and database schema
You learn how to structure a Python project with proper dependency management and database migrations. The schema design shows how to separate logical media from physical replicas, store metadata in base and override layers, and track jobs with stable config versus mutable checkpoint data.

**Exercise:** Add a new metadata field to the base metadata table. Write the migration, apply it, then write code to populate that field during extraction.

**Check question:** Why does PAM store base metadata and user overrides in separate structures rather than overwriting the extracted values?

**What was built:** Python project scaffold with `pyproject.toml` (setuptools, src layout, PySide6/Pillow/cryptography deps, `pam` console script). XDG-aware `src/pam/config.py` resolves data/config/cache dirs and creates them on load/save. `src/pam/logging_config.py` adds rotating file (5 MB × 3 backups) plus console handlers. `src/pam/db/schema.py` wraps SQLite with WAL and foreign keys and runs numbered `.sql` migrations from `src/pam/db/migrations/`, recording applied versions in `schema_migrations`. `001_initial.sql` creates 15 tables: storage spaces, logical media, replicas, base metadata, metadata overrides, tags, assignments, tag groups/dependencies/history, jobs, job events, tombstones, and ingestion sources/items. CLI entry points are `pam` and `python -m pam.db.migrate`. `README.md` documents dependencies, XDG paths, and the Linux Mint target. Nothing differed from the plan.

## Step 2: Storage space registration and identity
You learn how Linux identifies storage devices with UUIDs and how to distinguish a physical device from partitions on that device. This is fundamental to calculating whether two copies are truly independent.

**Exercise:** Connect a USB drive with two partitions. Verify that PAM recognizes them as the same physical device.

**Check question:** Why must PAM never count two partitions on the same physical drive as independent copies?

**What was built:** `src/pam/storage/models.py` defines `DetectedStorage`, `RegisteredStorage`, and `StorageType`. Each space carries two separate identities: `storage_id` (from filesystem UUID, so it survives mount-path changes) and `physical_device_id` (the backing disk, used for independence). `src/pam/storage/discovery.py` provides a `DeviceResolver` protocol with `SysfsDeviceResolver` (reads `/proc/self/mountinfo` and `lsblk`, no root needed) and `StaticDeviceResolver` for injected topologies. `src/pam/storage/local.py` adds `LocalStorageDiscovery` (finds mount points, rejects pseudo-filesystems and plain directories), `StorageRegistry` (persists registration, selection, verification, availability; re-registering after a remount keeps the same id), and the independence helpers `independent_device_keys` and `count_independent_verified`, which count only verified, available spaces and collapse same-disk partitions to one key. Two real bugs were found and fixed while testing against this machine: the resolver missed btrfs subvolume mounts such as `/`, and it reported the autofs parent for `/mnt/d` instead of the filesystem mounted there. 76 tests pass; the target script now prints real device resolution and the independence count.

## Step 3: Content hashing and logical media identity
You learn how SHA-256 hashing creates a stable identifier for file content, enabling duplicate detection and integrity verification throughout the system.

**Exercise:** Hash two identical files with different names. Verify PAM treats them as one logical media item.

**Check question:** What would go wrong if PAM used filenames instead of content hashes as the primary identifier?

**What was built:** `src/pam/media/hasher.py` hashes files in 1 MB chunks with SHA-256, reporting `(bytes_read, total)` to an optional progress callback and honouring a `should_cancel` callback between chunks. `hashes_match()` returns False when either hash is missing, so an unknown hash can never pass as verification evidence. `src/pam/media/models.py` defines `MediaType` (image/video/unsupported) with extension-based classification, and `MediaRepository`, where the database's `content_hash` UNIQUE constraint enforces one logical item per distinct content. `get_or_create()` returns the existing item for a known hash and records the new path as an additional source, so duplicates become one logical item with several sources. `src/pam/media/filenames.py` produces collision-safe names using a numeric suffix (`photo.jpg` → `photo (2).jpg`) while the media id stays unchanged, and `src/pam/media/repository.py` provides `MediaService` and `new_media_id()`. Two bugs were caught by tests: `add_source_reference` read a stale row, and `get_or_create` returned a stale object after adding a source. 123 tests pass; the target script now cross-checks PAM's SHA-256 against `sha256sum` and measures throughput on the target filesystem.

## Step 4: Physical replica tracking and verification
You learn the replica state machine that tracks the journey from "planned" to "verified" and how only verified replicas count toward safety guarantees.

**Exercise:** Corrupt a replica file by modifying one byte. Run verification and observe the state transition to "corrupted."

**Check question:** Why does PAM have a "copied but not yet verified" state instead of considering the copy immediately safe?

**What was built:** `src/pam/replication/state_machine.py` declares the seven replica states (`planned`, `copying`, `copied_unverified`, `verified`, `missing`, `corrupted`, `failed`) and an explicit transition table, so illegal moves such as `planned → verified` are rejected with `InvalidTransition` instead of being written. `src/pam/replication/models.py` adds the `Replica` record (media id, storage id, path, state, verified hash/time) plus `StorageSpaceRef`, which derives an independence key from the physical device id so two partitions of one disk collapse to one key. `src/pam/replication/verifier.py` re-hashes the replica file and compares it with the logical media hash: an exact match is `verified`, a different hash is `corrupted`, an absent file is `missing`, and it never trusts a previously recorded state. `src/pam/replication/repository.py` (an extra file beyond the plan) persists replicas, applies transitions using the stored row as the source of truth so a stale object cannot drive an illegal move, marks all replicas on an unavailable storage space as `missing`, and provides `IndependenceCounter.independent_verified_count()` and `has_two_independent_copies()`. Only verified replicas on available, verified storage spaces on distinct physical devices count. 169 tests pass, and `tests/target_validate.sh` gained a `REPLICA_STATE` section that exercises the state machine, corruption detection, missing detection and storage-unavailable invalidation against the real target filesystem.

## Step 5: Metadata extraction with ExifTool and FFprobe
You learn how to wrap external command-line tools, parse their JSON output, and handle cases where tools are unavailable.

**Exercise:** Extract metadata from a JPEG that has no EXIF data. What fields are still available?

**Check question:** Why does PAM use external tools instead of building a metadata parser into the application?

**What was built:** `src/pam/metadata/extractors/exiftool.py` wraps ExifTool with `-json -G1 -n` so EXIF, IPTC and XMP tags arrive as structured JSON rather than scraped text, filtering `SourceFile`-style noise and flattening structured values into `group:key` leaves instead of storing a Python repr. `src/pam/metadata/extractors/ffprobe.py` wraps FFprobe with `-print_format json -show_format -show_streams`, mapping the interesting stream and format tags to friendly names (`duration` → `duration_seconds`, `codec_name` → `codec`). `src/pam/metadata/registry.py` holds every extractor and supports enable/disable plus availability reporting; extraction returns one `ExtractionResult` per extractor with a status of `ok`, `unavailable` or `failed`, so a missing tool is reported rather than raised and never stops the others. `src/pam/metadata/models.py` classifies each field as text, number or datetime (numeric keys and date-like keys are decided by name, plus a numeric sanity check so a non-numeric "width" stays text), and `normalise_datetime()` converts exiftool's `2024:05:01 12:30:00` shape and timezone offsets to UTC while returning anything unparsable unchanged. `src/pam/metadata/store.py` (an extra file beyond the plan) persists the base layer into `media_metadata` with an upsert on `(media_id, field_name)`, and a failed or unavailable extraction writes nothing, so previous extracted values are never wiped. A real MP4 built by ffmpeg yielded 70 fields with correct codec, width, height and a positive duration; 230 tests pass. `tests/target_validate.sh` gained a `METADATA` section that reports tool availability, extracts from a real image and a real video on the target filesystem, and asserts an unavailable extractor stores nothing. ExifTool is not installed on the dev machine, so its live path is covered only by the target script and by tests using a faked executable.

## Step 6: Metadata override layer and user corrections
You learn how to implement a two-layer data model where user edits preserve the original extracted values.

**Exercise:** Extract metadata from a photo with wrong date, store a user override with correct date, then re-extract. Verify override persists and original extraction updates.

**Check question:** When would you want to see the original extracted metadata even though an override exists?

**What was built:** `src/pam/metadata/overrides.py` writes user corrections into the separate `metadata_overrides` table with an upsert on `(media_id, field_name)`, so a correction replaces the previous correction but never touches the extracted base value in `media_metadata`. An empty or `None` value is stored as a deliberate clearing rather than being dropped, and datetime overrides are normalised to UTC like the base layer. `src/pam/metadata/merge.py` presents the effective view: `MetadataMerger.merge()` returns a `MergedMetadata` whose `MergedField`s carry the effective value, the source (`override`, `base` or `none`), and *both* underlying values, so the original extraction is always still available. The merge is strictly read-only — it never writes, which is why a re-extraction can update the base layer without ever losing a correction. `MetadataMerger.merge_field()` and `effective_value()` handle single fields, and `overridden_fields` / `corrected_fields` separate "the user touched this" from "the user changed this". 269 tests pass, and `tests/target_validate.sh` gained an `OVERRIDES` section that checks on the real target database that an override wins over the base value, the base value survives, a field with no override falls back to the base, a re-extraction does not destroy the correction, and clearing the override restores the extracted value.

## Step 7: Job system with persistent state and checkpoints
You learn how to design a job system that persists across application restarts and uses checkpoint data for safe resumption.

**Exercise:** Start a copy job, record checkpoint data after 50% progress, then simulate restart. Verify job resumes from checkpoint.

**Check question:** Why does PAM separate job_config (stable intent) from checkpoint_data (mutable progress)?

**What was built:** `src/pam/jobs/models.py` defines the four confirmed priorities (`critical` → `high` → `normal` → `low`) with `default_priority()` mapping job types onto them (recovery and consistency are critical, ingest/replicate/delete high, metadata/catalogue normal, thumbnails/indexing/integrity low), plus a job state machine where `succeeded` and `cancelled` are terminal and a pending job cannot jump straight to succeeded. `worker_thread_limit()` applies the 70%-of-CPU-threads policy to whatever the device reports, with an explicit override always winning. `src/pam/jobs/checkpoint.py` keeps the checkpoint as its own value object (cursor, processed count, total, extra details) and deliberately treats an unreadable checkpoint as *no progress*, because a checkpoint that cannot be read must never be read as permission to skip work. `src/pam/jobs/scheduler.py` is the only writer of the `jobs` table: it creates parent and child jobs, orders the pending queue by priority then age so no job starves, records state changes and priority changes as events, and keeps `job_config` (stable intent) separate from `checkpoint_data` (mutable progress). `src/pam/jobs/worker.py` runs jobs on a bounded `ThreadPoolExecutor`; a `JobContext` gives the job its checkpoint and a cancellation flag, and `save_checkpoint()` writes to the database *before* the job continues so an interrupted job leaves the last position it actually reached. Cancellation only takes effect between units of work, so a job always stops on a checkpoint boundary. One real bug surfaced here: a SQLite connection belongs to the thread that made it, so the worker pool could not use the main connection; `Database.thread_connect()` now hands out a per-thread connection and `JobScheduler` accepts a connection factory. 340 tests pass, and `tests/target_validate.sh` gained a `JOBS` section that checks the 70% worker limit against the target's real CPU count, the priority hierarchy, a parent job with children, critical-first queue ordering, checkpoint persistence, and that a failing job is marked failed with its message.

## Step 8: Safe job resumption and crash recovery
You learn conservative crash recovery that verifies filesystem state before assuming an interrupted operation completed successfully.

**Exercise:** Start a copy operation, kill the application mid-copy, restart, and observe reconciliation checking actual file state.

**Check question:** Why must destructive operations be marked for manual review after a crash instead of auto-resuming?

**What was built:** `src/pam/jobs/reconciliation.py` follows one rule: **never trust what a job recorded about itself**. A job that says "running" proves nothing, so every check asks the filesystem. `Reconciler.check_file()` returns a `FileCheck` whose outcome is `verified` (the file exists and its content hash matches), `corrupted` (it exists but the content is wrong), `missing` (it is not there) or `unverified` (it exists but there was no hash to check it against — presence is not proof of correctness). `reconcile_job()` then decides one of four `RecoveryAction`s: `MARK_SUCCEEDED` (the filesystem proves the work is done), `RESUME` (the work is incomplete but provably safe to redo, because the source is intact), `NEEDS_REVIEW` (it cannot be decided safely) or `LEAVE` (nothing to do). A destructive job type is *never* replayed automatically: it only reaches `MARK_SUCCEEDED` when the tombstone table proves the deletion already happened, otherwise it goes to `NEEDS_REVIEW` with the reason recorded. `src/pam/jobs/recovery.py` applies those decisions: confirmed-complete jobs are marked succeeded, requeued jobs are moved out of `running` and left `paused` so the pool can pick them up deliberately rather than racing it, and review jobs get an event explaining exactly why. Every decision is reported in a `ReconciliationReport` and a `RecoveryOutcome`, with reasons per job, so nothing happens silently. Recovery is also idempotent: running it twice does not change a job it already confirmed. One bug surfaced during this step — the recovery code was branching on a stale `job.state` object, so a job that had just been transitioned was rejected as "cannot resume from state running"; the code now tracks the current state through each transition. 384 tests pass, and `tests/target_validate.sh` gained a `RECOVERY` section that simulates a crash across four jobs on the real target filesystem (one copy completed, one half-written, one never written, one interrupted deletion) and checks that only the completed one is called a success, the deletion needs review, no real file was touched, and a second recovery run changes nothing.

## Step 9: Directory and removable media ingestion workflow
You learn how to build a review-before-commit workflow where users see what will be ingested and can skip items.

**Exercise:** Import a directory containing both photos and text files. Verify text files can be skipped and remain at source.

**Check question:** Why do skipped items never become deletion candidates?

**What was built:** `src/pam/ingestion/models.py` defines the three inclusion states (`accept`, `skip`, `pending`) and the `IngestionItem.is_deletion_candidate` property, which is true only for an accepted item. `src/pam/ingestion/discovery.py` walks a directory read-only, skipping hidden and system folders (`lost+found`, `@eaDir`, `.Trash` and similar), refusing to follow symlinks by default (a link can point outside the chosen directory and quietly widen the scope of the import), and honouring a max depth and a minimum file size. It only offers files PAM can classify as image or video; unsupported files are never candidates, because a wrong classification would send a file into the wrong pipeline. A removable device is identified by the *filesystem UUID* of the filesystem behind it, so the same drive keeps the same identity across reboots even when its mount point changes. `src/pam/ingestion/workflow.py` ties it together: discovery records items as `pending` and never overwrites an earlier decision, so re-running discovery does not lose the user's work; metadata is extracted during discovery so the user can review it before deciding; `accept_all`/`skip_all` apply bulk decisions, optionally to a named subset; skipped items can always be found again with `find_skipped()` and put back with `reinclude()`. `commit()` creates one high-priority parent job plus one child job per **accepted** item only — a skipped or pending item never becomes a job, so the archive never acts on a file the user did not approve. `ingest_item()` registers the content, which means duplicate content becomes one logical item with several source paths, and records the original source path for every accepted item. 431 tests pass, and `tests/target_validate.sh` gained an `INGESTION` section that runs the whole review-before-commit workflow on the real target filesystem with a mix of images, a video, a subdirectory and a text file, and checks that the text file is not a candidate, that a skipped file is still at its source, that bulk decisions apply, that jobs are created only for accepted items, and that every accepted item keeps its original source path.

## Step 10: Local replication to selected storage spaces
You learn how to copy files to multiple destinations, track each copy's state independently, and verify each copy matches the original hash.

**Exercise:** Replicate one media item to two registered storage spaces. Verify both replicas reach "verified" state.

**Check question:** What happens if one replica copy succeeds but verification fails?

**What was built:** `src/pam/replication/copier.py` copies files safely: the bytes are written to a temporary name (`<name>.pam-partial`), flushed and `fsync`ed, and only then renamed into place with `os.replace`. That ordering is the point — a crash in the middle of a copy can never leave a file that *looks* finished, because the finished name only appears after the complete content is on disk. A failed write removes its own temporary file, and an existing destination is never overwritten unless `overwrite` is explicitly set; the filename is made unique instead, so somebody else's file is never clobbered. `clean_partial_files()` removes only files with the PAM partial suffix, never real media. `src/pam/replication/local.py` drives the full lifecycle the plan asks for: `planned` → `copying` → `copied_unverified` → `verified`. The replica record is created in `planned` state *before* the copy starts, so an interrupted copy is visible in the database rather than invisible; `copied_unverified` means the bytes are there but have not been re-hashed, and only a re-hash that matches the logical media's hash moves it to `verified`. A failed copy is marked `failed` with the reason, not left in a half-state, so the archive never counts a copy it has not proven. `BatchOutcome` reports the verified and failed counts across all target spaces so the caller can see at a glance whether the two-copy rule can be satisfied. Two bugs surfaced during this step. First, `MediaService.register_file()` hardcoded `media_type=UNSUPPORTED` instead of classifying the file, so every ingested item landed in the archive's "Unsupported" folder — it now classifies from the filename. Second, the target script initially replicated to *all* selected spaces, including the ones earlier sections had registered; the section now selects only its own two spaces so the check is deterministic. 463 tests pass, and `tests/target_validate.sh` gained a `REPLICATION` section that replicates a real 64 KB file to two registered spaces on the target filesystem, confirms both replicas reach `verified` with the right hash, re-hashes the actual files on disk, checks that no partial copies were left behind, and confirms the two disks satisfy the two-independent-copies rule.

## Step 11: Deletion eligibility and source deletion workflow
You learn the two-independent-verified-copy rule and how to calculate independence using physical device identity.

**Exercise:** Create one verified replica on a different partition of the same disk. Verify source is not deletion-eligible.

**Check question:** Why does reconnect-triggered deletion use one confirmation for the batch instead of one per file?

**What was built:** `src/pam/deletion/eligibility.py` calculates, and never deletes. `EligibilityCalculator.evaluate()` returns an `EligibilityResult` with a status and a plain-language reason: `ELIGIBLE`, `INSUFFICIENT_COPIES`, `NOT_INDEPENDENT`, `SKIPPED`, `PENDING`, `SOURCE_MISSING` or `SOURCE_IS_ARCHIVE`. The count is the number of *distinct independence keys* among the counted replicas, not the number of replicas — two partitions of one disk share a `local:<physical_device_id>` key and collapse to one, while a cloud space gets its own `cloud:<storage_id>` key and is independent of any local disk. A replica only counts when its state is `verified` *and* its storage space is registered, available and verified, so an unplugged disk or an unregistered space contributes nothing. A skipped or pending ingestion item is never a candidate, and a source path inside a space's `PAM/Media` tree is excluded, because that is a managed replica rather than an original — deleting it would destroy one of the very copies that made the item eligible. `src/pam/deletion/workflow.py` does the deleting. `delete()` raises `ConfirmationRequired` unless `confirmed=True`, and `request_confirmation()` builds the text the user approves, naming each file and stating that it has two verified copies on independent devices. Crucially, the eligibility rule is **re-checked immediately before each file is removed**, not trusted from the earlier review: a disk that was unplugged between the review and the confirmation stops that deletion with `NOT_ELIGIBLE` and leaves the source in place. Each successful deletion writes a minimal tombstone (media id, content hash, filename, source path, reason, timestamp) and drops the deleted path from the media's source list, while the logical item and its verified replicas stay untouched. Failures are reported per file and never hidden, and no tombstone is written for a failed deletion. 497 tests pass. The target script gained a `DELETION` section that proves on the real filesystem that two disks make a source eligible while two partitions of one disk do not (count = 1), that deletion is refused without confirmation, that a confirmed deletion removes the source but leaves both verified copies on disk, and that a correct tombstone is written. Two unrelated issues surfaced along the way: my new test helper hashed the wrong bytes, and the pre-existing Step 7 queue test was flaky because `created_at` has millisecond resolution — two jobs created in the same millisecond fell back to a random `job_id` tiebreak. `Job` now carries its monotonically increasing row id and the queue orders by it, with a new test that forces the tie so the flake cannot come back.

## Step 12: Missing replica detection and reconnection reconciliation
You learn how to handle storage devices that disconnect and reconnect, marking replicas missing when unavailable and re-verifying on reconnection.

**Exercise:** Disconnect a storage device, observe replicas marked missing, reconnect, observe re-verification.

**Check question:** Why must PAM re-verify replicas after reconnection instead of trusting the previous verified state?

**What was built:** `src/pam/replication/reconciliation.py` keeps the archive's view of storage honest. `StorageReconciler.disconnect()` marks a space unavailable and moves every replica on it to `missing`. That is deliberate: a copy that cannot be seen cannot be counted, so leaving it `verified` would quietly weaken the two-copy rule at exactly the moment it matters most. `reconnect()` marks the space available again and then *re-checks every missing replica against the actual bytes on disk*, hashing it against the logical media's content hash. Only an exact match restores `verified`; a file that was damaged while the disk was away comes back as `corrupted`, and one that was deleted comes back as `missing`. A space whose mount point changed can have its path updated at the same time, which is what happens in practice when a removable drive comes back at a different mount point. `scan_storage()` is a read-only look at what is really there, for the case where PAM wants to know without changing anything. `src/pam/deletion/reconnect.py` handles the user-facing part, and this is where the spec's specific request matters: the user asked for **one** Yes/No confirmation for the batch, not one prompt per file. `ReconnectWorkflow.prepare()` works out what became *newly* eligible by comparing against the set of media ids that were eligible before the reconnect, and builds a single prompt naming every affected file. `confirm()` answers for the whole batch at once — there is deliberately no way to approve some files and not others here, because that case belongs to the Deletion section. Declining the batch deletes nothing and returns nothing at all. 520 tests pass. The target script gained a `RECONNECT` section that disconnects a real device, confirms the replicas go `missing` and the sources stop being eligible, reconnects it, confirms the replicas are re-verified against the real bytes, checks that one single prompt covers the whole batch, that declining deletes nothing, that confirming deletes the batch while both verified copies survive, and that a copy damaged while the disk was away comes back `corrupted` rather than `verified` and does not make its source eligible again.

## Step 13: Corruption detection, isolation, and recovery
You learn how integrity scanning protects against bit rot and how corrupted replicas are isolated from normal use.

**Exercise:** Manually corrupt a replica, run integrity scan, verify replica marked corrupted and excluded from deletion eligibility.

**Check question:** How does recovery determine which replica is the healthy source for re-copying?

**What was built:** `src/pam/integrity/scanner.py` re-hashes every replica that claims to be `verified` and compares the result against the logical media's content hash. A mismatch produces a `ScanResult` with status `corrupted`, and the scanner immediately moves the replica's stored state to `corrupted` through the repository — so the transition table and the stored row stay in charge rather than a bypass. Isolation is the whole point: `is_isolated()` reports a corrupted replica as unusable, and because the eligibility calculator only counts `verified` replicas, a corrupted copy is *as good as absent* to the two-copy rule. That is why a silent hash mismatch is the most dangerous failure in the whole design — it looks healthy, and the scanner exists to make it not look healthy. A replica whose logical media cannot be found is reported `orphaned` rather than assumed good, because an unknown hash is never evidence. `src/pam/replication/recovery.py` restores broken copies. `healthy_source()` prefers a verified replica (proven to hold the right bytes) and falls back to the original source path, so recovery still works when the only good copy left is the original. `recover()` requires explicit confirmation and names both the broken copy and where the replacement comes from, because overwriting a file on a storage space is not something to do quietly. The recovery deliberately removes the broken file *before* writing the new one, so a failed write leaves a missing copy rather than a corrupt one — missing is the safer of the two. The restored copy is re-hashed afterwards and only reaches `verified` if it matches, so nothing is ever called healthy on the strength of the copy having succeeded. 551 tests pass. The target script gained an `INTEGRITY` section that overwrites one real copy on disk with different bytes, runs the scan, confirms the damage is detected by hash and isolated and the source is no longer eligible, confirms recovery is refused without confirmation and the prompt names the broken copy, then recovers it and confirms the restored file really does hash to the original, the two-copy rule is restored, and a second scan comes back clean. One cosmetic bug surfaced: the prompt read "1 copy need to be restored"; it now reads "1 copy needs".

## Step 14: Tag system with IDs, autocomplete, and manual assignment
You learn how stable tag IDs enable tag renaming and how autocomplete improves tagging workflow efficiency.

**Exercise:** Create tag "vacation2024", assign to 10 items, rename tag to "vacation-2024", verify assignments preserved.

**Check question:** Why use tag IDs instead of tag names as the foreign key in assignment records?

**What was built:** `src/pam/tags/models.py` separates the two identities that make tags safe to rename: `tag_id` is stable and never changes, while `name` is what the user sees and types. `src/pam/tags/repository.py` enforces the uniqueness rule the spec asks for — the database declares `name UNIQUE COLLATE NOCASE`, so "Holiday" and "holiday" cannot both exist, and the repository converts that into a clear `DuplicateTagError` carrying the existing tag's id rather than leaking an integrity error. Names are trimmed on the way in, so a stray space cannot create a near-duplicate. Assignment is `INSERT OR IGNORE`, because the outcome that matters is that the item *has* the tag; tagging twice is not an error. `assign_many()` returns how many assignments were genuinely new, so a bulk action never claims to have changed everything when most of it was already tagged, and `create_if_missing()` is what the UI uses so that tagging with an existing name reuses the tag instead of failing. `src/pam/tags/autocomplete.py` does a case-insensitive prefix match over existing tag names, ordered exact-match-first then by length then alphabetically, so the list stays stable while the user keeps typing. An empty prefix deliberately returns nothing: dumping every tag the moment the field is focused is noise rather than help. Groups are supported as named sets of tag ids, with `dependent_groups()` answering the question the spec requires be asked before a tag is deleted, and the people-related grouping uses the exact wording "family and friends". 586 tests pass. The target script gained a `TAGS` section that creates a tag on the real database, proves a duplicate name and a case-variant duplicate are both refused, proves renaming keeps the tag id and preserves every assignment, tags four items in bulk and proves a second pass reports zero new assignments, proves autocomplete finds existing names and returns nothing for an empty or non-matching prefix, and proves deleting a tag takes its assignments with it.

## Step 15: Automatic tag suggestions
You learn how to analyze metadata to generate useful tag suggestions and present them for user review before acceptance.

**Exercise:** Ingest photos with location metadata. Verify location-based tag suggestions appear for user review.

**Check question:** Why must automatic tag suggestions be reviewed by the user instead of applied immediately?

**What was built:** `src/pam/metadata/analyzers.py` is where tags are proposed, and each analyzer produces only *candidates* — it never touches the database. Five analyzers exist: `DateAnalyzer` suggests the year and the season from the capture date, and will not invent a year from text it cannot parse (an unparseable date yields nothing rather than a guess); `LocationAnalyzer` suggests a place and adds "geotagged" when the file carries GPS coordinates, splitting "Mumbai, India" into "Mumbai" rather than one long name; `MediaTypeAnalyzer` suggests "photo" or "video"; `CameraAnalyzer` combines make and model into "Canon EOS R6" only when the model does not already name the maker; and `FilenameAnalyzer` uses the *folder* an item came from, never the filename, because "IMG_1234.jpg" is noise. Field matching is on the tail of the field name rather than a list of every spelling, because the same fact appears as `EXIF:Model`, `IFD0:Model` and ffprobe's own names. `AnalyzerRegistry.default()` deduplicates by lowercased name and keeps the candidate with the higher confidence, so a date read from EXIF wins over a folder name. `src/pam/tags/suggestions.py` handles the review. `SuggestionService.suggest()` builds a `SuggestionReview` full of *proposed* suggestions and marks anything the item already has as `already_assigned` so it is never offered twice; it reads the **merged** metadata, so a user-corrected date is used in preference to a wrong one in the file. The user then accepts, rejects, or modifies each one — a modification is really an acceptance with a different name, which is why it applies the same way. Critically, `apply()` only touches accepted suggestions, and it stores them as `automatic` assignments so a suggested tag can always be told apart from one the user typed. `apply_decision()` wraps the whole flow in one call. 624 tests pass. The target script gained a `SUGGESTIONS` section that stores a realistic extraction (date, city, make, model), runs the analyzers and confirms year/season/city/camera/photo/folder candidates all appear, confirms nothing is applied before the user decides, then reviews the list and confirms the accepted tags are applied as `automatic` while the rejected "photo" and the renamed "spring" are not, that an already-applied tag is not offered again, and that an unparseable date suggests no year.

## Step 16: Boolean tag filtering with AND and OR
You learn how to translate set logic into SQL queries that efficiently filter large media collections.

**Exercise:** Create two tags, assign first to items A and B, second to items B and C. Verify AND returns only B, OR returns A, B, C.

**Check question:** How would you implement "all items tagged X but not tagged Y" using Boolean logic?

**What was built:** `src/pam/tags/query.py` builds the SQL and `src/pam/tags/filtering.py` runs it, kept apart because the SQL is the part that is easy to get subtly wrong. Two shapes exist. **AND** groups the assignments and keeps the groups carrying as many *distinct* tags as were asked for — `COUNT(DISTINCT a.tag_id) = ?` — so an item is only matched when it genuinely carries every tag, and an item double-tagged with the same tag cannot inflate the count. **OR** keeps the items whose id appears in the tagged set. Both shapes exclude soft-deleted media, because a deleted item is no longer in the archive whatever it used to be tagged with. `TagFilter.count()` is a separate, cheaper query so the result count is available *before* any items are fetched — a filter that would return twenty thousand photos should say so first — and `preview()` renders "holiday AND summer" for the UI. Two deliberate decisions came out of writing it. First, names are resolved to ids case-insensitively and with whitespace stripped, because "Holiday " is the same tag as "Holiday". Second, and the more interesting one: in **AND** mode a name that does not exist makes the whole filter unsatisfiable, so the query is emptied rather than the unknown name silently dropped. Silently dropping it would *widen* the filter and show results the user never asked for, which is exactly the wrong direction for an archive tool to be wrong in. In **OR** mode the opposite is true — one missing name is harmless, because the other tags still match — so there the unknown tag is only reported, and the user can be told about it rather than being shown an empty archive with no explanation. 646 tests pass. The target script gained a `FILTERING` section proving, on the real database, that AND with two tags returns only the item carrying both, that OR with the same two tags returns three items including one with only the first tag and one with only the second, that the count query and the executed query agree, that AND and OR behave identically for a single tag, that a soft-deleted item stops matching immediately, that tag names match case-insensitively and trimmed, and that an unknown tag makes AND return nothing (reported in `unknown_tags`) while OR still matches on the tag that does exist.

## Step 17: Temporary tag groups with history and pinning
You learn how to store structured search expressions, maintain history, and handle tag deletion dependencies.

**Exercise:** Create group "(family OR friends) AND vacation", use it twice to verify history, delete "family" tag and verify dependency prompt.

**Check question:** Why must tag deletion check for dependent groups instead of silently rewriting group expressions?

**What was built:** `src/pam/tags/expressions.py` defines a tiny expression grammar — `tag`, `not`, `and`, `or` — stored as structured data rather than as a string that has to be parsed back. Every node knows the tag ids it refers to, which is what lets PAM answer "which groups depend on this tag?" without a second bookkeeping structure that could drift out of step. The grammar is deliberately small: "everything tagged X except Y" is `not(tag(X))`, and nesting is allowed but never required, so an expression stays readable. `display_text()` renders it the way the user thinks about it ("(holiday AND summer)"), with the tag ids resolved to names. Anything unrecognised in stored JSON raises rather than being quietly ignored — a group whose expression cannot be read is a group that cannot be evaluated, and silently matching nothing would be the dangerous direction to fail in. `src/pam/tags/groups.py` is where the spec's harder requirements live. A group is temporary by default and reusable once pinned; pinning also makes it permanent, and pinned groups sort first. `use()` is what records an expression in the history, so the history is a record of what the user actually did rather than of everything that was ever defined. `src/pam/tags/history.py` keeps it append-only — an entry is never rewritten — and records the *expression*, not the outcome, because recording what matched would go stale the moment a tag was applied somewhere. The most important rule is the last one in the step: **deleting a tag never rewrites a dependent group's expression.** The expression keeps naming the tag that no longer exists, the group is reported `broken`, and `check_tag_deletion()` gives the user a `DependencyReport` naming the affected groups and how many items carry the tag *before* anything is deleted. Silently editing the expression away would change what the group means without the user asking, and for an archive that is the kind of quiet change that is impossible to notice later. This needed a schema change, so migration `002_tag_group_history.sql` adds a stable `history_id` to the history table and an `is_pinned_at` stamp to groups; `SCHEMA_VERSION` moved to 2 and the Step 1 migration tests were updated to expect both migrations rather than one. 687 tests pass. The target script gained a `GROUPS` section that creates an AND group and an OR group on the real database, confirms the definition is shown readably, confirms using a group records it in the history, confirms pinning works and pinned groups list first, confirms the dependency check names the affected group and its item count, then deletes a tag and confirms the group's expression is byte-for-byte unchanged and the group is reported `broken` rather than quietly edited.

## Step 18: Thumbnail generation with Pillow
You learn lazy generation strategies that balance responsiveness with eventual completeness.

**Exercise:** Open archive with 100 items, verify only visible thumbnails generate, scroll and verify new thumbnails generate on demand.

**Check question:** Why generate thumbnails at Low priority instead of High priority during ingestion?

**What was built:** `src/pam/thumbnails/cache.py` is a plain directory of files where the filename *is* the key — `{media_id}_{size}.webp`. Using the media id rather than the original filename is the load-bearing decision: two different items can have the same filename, and their thumbnails must not collide, while the media id is unique by construction. A zero-length file counts as missing, because a thumbnail interrupted halfway is not a thumbnail, and writes go to `<name>.pam-partial` then rename into place so a reader can never see a half-written file. The cache lives under `~/.cache/pam/thumbnails`, so it is disposable by design: it can always be regenerated from the media, and a cache wipe costs nothing but time. `src/pam/thumbnails/generator.py` does the encoding. Images go through Pillow and are saved as WebP with the aspect ratio preserved and never cropped — the size is the limit on the *long* edge, and a smaller image is never scaled up, because upscaling only produces a blurry thumbnail. Videos go through FFmpeg's first frame and then the same Pillow path, so a video thumbnail is not a special case in the cache. The failure behaviour is deliberately one-directional: an unreadable file is reported as `unavailable` (or `failed`) with no path, and **no empty file is ever written to the cache**. A broken entry is worse than no entry, because it looks real and it will be trusted later. `src/pam/thumbnails/service.py` answers "where are the bytes?", which is not a simple question when one logical item has many physical copies. The order is a verified replica on an available space first, then the original source path recorded at ingestion, then a miss. A replica in `missing` or `corrupted` state is not a source — for the same reason PAM refuses to count it toward the two-copy rule. `queue()` creates one job per item at `Priority.LOW`, and only for items that are not already cached, so a rescan never redoes finished work and a gridful of thumbnails can never delay replication, ingestion, or deletion. That is the answer to the check question: thumbnails are the one category of work whose result nobody is *waiting* for, and Low priority means that stays true even when the machine is busy protecting the archive. 724 tests pass. The target script gained a `THUMBNAILS` section that writes a real JPEG with Pillow and confirms the thumbnail is a 128px WebP with the aspect ratio intact, that a second request is served from the cache and that a different size or a different media id is a different entry, that an unreadable file is reported as unavailable with nothing written to the cache, that a real 320x240 video written with `lavfi` produces a 128px WebP of a genuine non-flat frame, that the on-demand request makes exactly one thumbnail and reuses it on the second call, and that the queued job carries the media id and is Low priority.

## Step 19: Archive browsing UI with lazy loading
You learn virtual scrolling that renders only visible items and conditional preview panels based on selection state.

**Exercise:** Select one item and verify preview shows, select multiple items and verify bulk actions show, deselect and verify panel hides.

**Check question:** Why hide the preview panel when nothing is selected instead of showing a placeholder?

**What was built:** `src/pam/ui/main_window.py` puts the six sections in the order the specification fixes — Archive, Search, Ingestion, Deletion, Catalogue, Storage — and leaves the unbuilt ones *visible but disabled*. A navigation that silently drops the sections that do not exist yet looks broken rather than unfinished, which is the opposite of what is wanted. `src/pam/ui/archive/thumbnail_grid.py` is the virtual grid. It does not create a widget per item; it works out which items are inside the viewport, paints those, and reports them through `visibleRangeChanged`. With a million items in the archive, the cost of the grid is proportional to what is on the screen, not to the size of the archive. A little overscan (two rows above and below) keeps the grid from flashing while scrolling. The scroll handler in `browser.py` is **coalesced through a 120 ms single-shot timer**: a fast scroll produces dozens of events, and acting on each one would queue thumbnail jobs for items that were never actually seen. `src/pam/ui/archive/preview_panel.py` is where the interesting decision lives — the right-hand panel has exactly three states and they are mutually exclusive. No selection **hides the panel entirely**, which is the answer to the check question: there is no item to preview, so a placeholder frame would be a lie about what the panel is for, and a panel that says "nothing selected" takes up space and invites the user to wonder what it wants. One selection shows that item's preview; several show a bulk-actions panel instead, because with several items selected there is no single item to preview and pretending otherwise would be dishonest. The panel's state is tracked explicitly rather than read from `isVisible()`, because a widget in a window that has not been shown yet is not "visible" no matter what the panel is doing. The preview shows the **effective** metadata — the extracted base values with the user's corrections applied on top — and a corrected field is labelled as such, so the user sees what they believe is true and can see that they changed it. The panel is reused across selections, so the form is cleared each time; without that, the previous item's fields would linger next to the new item's, which is worse than showing nothing. `src/pam/ui/archive/browser.py` is the controller: it owns the model, wires the grid to the panel, and holds the built-in Image and Video classification filter. Only the items actually on screen get a thumbnail job, and those jobs are Low priority. A new console script `pam-gui` opens the window; the original `pam` still only prepares the database, so a headless machine can initialise PAM without a display. 761 tests pass, all under Qt's `offscreen` platform so they run without a display. The target script gained a `UI` section that seeds real items, confirms the grid shows them, confirms the Image and Video filters separate them correctly (scoped to this section's own items, since earlier sections share the database), confirms the right panel goes hidden → preview → bulk → hidden as the selection changes, confirms the visible range is a small fraction of the archive and that only Low-priority jobs are queued for items in it, and confirms the navigation order matches the specification.

## Step 20: Configurable quick search
You learn how to make search behavior user-controllable through settings rather than hardcoding which fields are searchable.

**Exercise:** Add a custom metadata field, enable it in search settings, verify quick search matches that field's content.

**Check question:** Why make quick-search fields configurable instead of always searching all metadata?

**What was built:** `src/pam/settings/search_fields.py` holds the setting — a list of field names kept in `~/.config/pam/search_fields.json`, with `original_filename` always searched and a sensible default set. `src/pam/search/quick.py` does the matching: case-insensitive substring match over the *effective* metadata (base + user overrides), all words required by default, plus tag names. `src/pam/ui/archive/quick_search.py` is the debounced search box with a result count, and `src/pam/ui/archive/search_fields_panel.py` is the checkbox panel that chooses the fields and saves immediately. The Archive browser applies the search and the Image/Video filter together. 48 new tests; the target script gained a QUICK_SEARCH section.

**Differed from the plan:** the plan named only four files; the settings panel lives in `src/pam/ui/archive/search_fields_panel.py` rather than inside `quick_search.py`, and `src/pam/settings/__init__.py` was added to make the package importable.

## Step 21: Advanced Search panel with ranges and Boolean logic
You learn query builder UI patterns that make complex searches accessible without requiring query language syntax knowledge.

**Exercise:** Build query for "vacation tag AND date between 2020-2025 AND resolution >1920px", verify correct results.

**Check question:** How does the advanced Search panel differ from quick search in the Archive section?

**What was built:** `src/pam/search/advanced.py` holds the engine — an `AdvancedQuery` with a tag condition and four ranges (date, file size, resolution, duration), all combined with AND, plus `SavedSearchService` for reusable queries (new table `saved_searches`, migration 003). The tag condition reuses the Step 17 expression language, so a saved tag group can be dropped straight in. `src/pam/ui/search/query_builder.py` is the builder: a tag row (all / any / none / all-except), four range rows with per-bound checkboxes, and a saved-query list. `src/pam/ui/search/panel.py` is the Search section: builder on the left, thumbnail grid on the right, matching the Archive layout, with the query shown as a sentence before it runs. The Search section is now enabled in the navigation. 60 new tests; the target script gained a SEARCH section.

**Differed from the plan:** the plan named only four files; `src/pam/ui/search/__init__.py` was added to make the package importable, and a migration (`003_saved_searches.sql`) was needed because a saved query has to survive a restart.

## Step 22: Ingestion UI with per-item inclusion states
You learn review-before-commit UI patterns that give users control before irreversible operations begin.

**Exercise:** Ingest directory, skip 3 items, verify they remain at source after ingestion completes, then re-include them in a second ingestion.

**Check question:** Why show Pending as a separate state instead of just Accept and Skip?

**What was built:** `src/pam/ui/ingestion/source_selector.py` picks the source — a typed or browsed directory, plus a list of removable devices read from the mount table on demand (not scanned in the background). `src/pam/ui/ingestion/review_grid.py` is the review table: one row per candidate, with the filename, size and a colour-coded combo box holding Accept / Skip / Pending. `src/pam/ui/ingestion/panel.py` is the section: it discovers the files, records every decision in the database through the Step 9 workflow, shows the count per state, filters the view by state, and creates ingestion jobs for the accepted items only. The Ingestion section is now enabled in the navigation. 38 new tests; the target script gained an INGESTION_UI section.

**Differed from the plan:** the plan named four files; `src/pam/ui/ingestion/__init__.py` was added to make the package importable. The source is added without a forced source type, so a removable device keeps its filesystem-UUID identity rather than being labelled by its mount point.

## Step 23: Optical media ingestion with imaging fallback
You learn progressive fallback strategies where fast methods are tried first and expensive recovery is used only when needed.

**Exercise:** Create a test scenario with partially unreadable optical media and observe direct extraction fail then imaging fallback succeed.

**Check question:** Why use ddrescue for imaging instead of a simple `dd` command?

**What was built:** `src/pam/ingestion/imaging.py` wraps `ddrescue` — it parses the tool's progress and summary lines, runs it with `-f -r` so the good sectors are read first and the bad ones are retried, and writes a recovery log. It also holds `ImageExtractor`, which takes the files out of an image with `bsdtar`, `xorriso` or `7z` (the first one that is installed). `src/pam/ingestion/optical.py` holds the workflow: `OpticalMediaDetector` finds optical drives from `/sys/block`, `OpticalIngestor` tries the direct read first and falls back to imaging when the read fails or is unreliable, and `OpticalExtractionReport` keeps the distinction the specification asks for — direct files, image-recovered files, and unreadable portions. `src/pam/ui/ingestion/optical_panel.py` is the UI: a disc list, an imaging progress bar, three separate lists (read directly / recovered from the image / what could not be read), and an "always image" checkbox. The panel is the second tab of the Ingestion section, and recovered files join the ordinary review grid. 40 new tests; the target script gained an OPTICAL section.

**Differed from the plan:** the plan named three files; `src/pam/ui/ingestion/optical_panel.py` was built as specified but the panel was also wired into the Ingestion section as a tab, because a disc is a different kind of source and does not fit the folder workflow. The imaging itself could not be exercised for real here — `ddrescue` is not installed on this machine and there is no optical drive — so the target script checks the tool's absence is reported honestly and notes what it could not test.

## Step 24: Metadata extractor management UI
You learn how to build management interfaces for modular components and how to handle unavailable dependencies gracefully.

**Exercise:** Disable ExifTool extractor, ingest image, verify extraction skipped, re-extract after enabling.

**Check question:** Why should PAM never automatically install system packages like ExifTool?

**What was built:** `src/pam/metadata/installation.py` holds the package names per distribution (Debian/Mint, Arch, Fedora), an inspector that reports whether each external tool is installed and builds the install-hint text, a small JSON-backed store for the enabled/disabled state in the config directory, and `ReExtractor`, which re-runs the enabled extractors over media already in the archive (only the base layer is touched, so user corrections survive). `src/pam/ui/ingestion/extractors_panel.py` lists ExifTool and FFprobe with their enabled state and availability, shows the install hint when a tool is missing, and offers a "Re-extract selected" action. The panel is the third tab of the Ingestion section. PAM never installs anything itself — it only shows the command. Nothing differed from the plan.

## Step 25: Storage management UI
You learn discovery-on-demand patterns that avoid continuous background scanning and how to present device-partition hierarchies clearly.

**Exercise:** Connect new USB drive while Storage section is open, click scan, verify new device appears in discovery list.

**Check question:** Why discover storage only when entering the Storage section instead of continuously scanning?

**What was built:** `src/pam/ui/storage/` holds the Storage section: `discovery_view.py` lists the detected spaces with their mount point, device, filesystem, capacity and the physical disk each one belongs to (so two partitions of one disk look like one device); `replica_view.py` shows the copies on the selected space with their state, where only `verified` counts; `panel.py` ties them together — it scans when the section is entered (and when the Scan button is pressed), lets the user register or skip each detected space (a skipped space is remembered in the config directory so it is not offered again), marks a registered space verified only when it is actually writable, re-checks the replica bytes on every scan, and marks a space that has gone away as unavailable so its copies stop counting. The section is now enabled in the navigation. Nothing differed from the plan.

## Step 26: Cloud provider integration with rclone
You learn how to wrap external tools that handle complex authentication and protocol variations across dozens of providers.

**Exercise:** Configure rclone with a test cloud provider, upload media, verify replica tracked with provider-specific metadata.

**Check question:** Why use rclone instead of implementing provider APIs directly in PAM?

**What was built:** `src/pam/storage/cloud/` holds the cloud layer: `rclone_adapter.py` wraps the `rclone` tool (list remotes, create a remote without a browser, list files for the inventory, read capacity, hash a remote file, upload and download) and turns every outcome into data — a missing `rclone` is reported as `unavailable`, never raised, and PAM never installs it; `provider_registry.py` keeps the provider list and each provider's limits in `~/.config/pam/cloud_providers.json` but keeps the *verification state* in the database (migration `004_cloud_providers`), so a hand-edited settings file cannot make an unchecked provider look verified; `bandwidth.py` holds the global cap, the per-provider allocations and the per-provider concurrency limits, and computes the effective limit by letting idle providers' shares be borrowed while scaling the claims down proportionally so the cap is never exceeded; `service.py` uploads media, records the cloud copy as a replica with the same state machine as a local one, verifies the remote's bytes against the original's content hash, and builds the inventory. `src/pam/ui/storage/cloud_view.py` adds a Cloud tab to the Storage section showing the providers, their state, capacity and speed, the auto-upload switch, and the inventory. The cloud space's independence key is `cloud:<provider>`, which never collides with a local device, and **only a verified provider's copies count toward the two-copy rule**. Two things differed from the plan: the plan listed four files and a `service.py` was added as the layer that ties the adapter, the registry and the replicas together; and rclone's `--bwlimit` reads a bare number as KiB/s rather than bytes/s, so the value is converted and given a `K` suffix. Nothing differed in the behaviour.

## Step 27: Global internet bandwidth management
You learn resource allocation patterns with global caps and per-consumer limits that dynamically adjust to actual usage.

**Exercise:** Set global bandwidth to 10 MB/s, configure two providers at 6 MB/s each, verify they share dynamically but never exceed global cap.

**Check question:** Why implement borrowing between providers instead of fixed static allocations?

**What was built:** `src/pam/settings/bandwidth.py` holds the user's preferences as ordinary data in `~/.config/pam/bandwidth.json`: the mode (adaptive or manual), the manual limit, the adaptive factor, the floor, and each provider's share and concurrency limit. `src/pam/jobs/bandwidth.py` holds the `BandwidthManager`, which owns the budget, watches what the transfers actually achieve (bytes moved and time taken, reported by the rclone adapter after every transfer), and works out the cap: in adaptive mode the cap is the **peak** rate the link has achieved times the factor, never below the floor; in manual mode it is exactly the number the user typed. The peak is used rather than the average so one slow provider cannot throttle the whole archive, and the floor stops the feedback loop that would otherwise lock the archive at whatever speed it happened to start at. A manual limit is always a ceiling the adaptive cap may not exceed. `src/pam/ui/settings/bandwidth_panel.py` is the settings UI: the mode, the limit, the measured usage, and one row per provider for its share and concurrency, all saved immediately on change. It sits as a third tab of the Storage section, next to the Cloud tab, and **shares one manager with the cloud transfers** so a limit the user sets is the limit the transfers actually get. Two things differed from the plan: the plan listed `src/pam/jobs/bandwidth.py` for the manager and `src/pam/settings/bandwidth.py` for the settings, and those roles were kept, but the panel needed to live in the Storage section rather than in a new Settings navigation entry (Step 32 builds the full settings screen); and the settings had to be written to the same config directory the cloud service reads, or the limit the user set would have been a different limit from the one used. Nothing differed in the behaviour.

## Step 28: Deletion UI and confirmation workflow
You learn explicit confirmation patterns for irreversible operations and how to present batch decisions clearly.

**Exercise:** Complete replication to two independent storage spaces, verify items appear in deletion candidates, cancel confirmation, verify source preserved.

**Check question:** Why show deletion candidates in a separate Deletion section instead of immediately after ingestion?

**What was built:** `src/pam/ui/deletion/candidates_view.py` is the table of source files that may be removed. Each row shows a tick box, the file name, the **full source path**, the number of **verified independent copies**, and the reason in words, so the user can see that the rule was applied rather than trusting that it was. The tick box rather than a row selection is what lets the user delete some candidates and leave the others alone. `src/pam/ui/deletion/confirmation_dialog.py` is the dialog that asks the question: it names every path, says that the archive keeps the verified copies, and says that the rule is re-checked at the moment of deletion. It has exactly two answers — Yes and No — and a `BatchConfirmationDialog` subclass for the reconnect case, which the user asked to be **one** question for the whole batch. `src/pam/ui/deletion/panel.py` is the section: a Candidates tab, a Results tab showing the outcome of every file individually (deleted, failed, not eligible any more, already gone — a partial failure is a failure and is never hidden behind a single "done"), and a Tombstones tab showing what was deleted, when, and why. Nothing is deleted without a selection *and* a confirmed dialog; a "No" leaves every file exactly where it was. The Deletion section is now enabled in the navigation. Two things differed from the plan: the plan listed four files and the panel needed one addition — the reconnect batch could not be built from the Deletion section alone, because by the time it looks, the copies have already been restored and it cannot tell what the reconnect made *newly* eligible, so the Storage section (which is what notices the reconnect) captures the eligible set beforehand and hands it over through a new `storageReconnected` signal, and the MainWindow wires the two panels together; and the section had to be enabled in the navigation, which the plan's file list did not mention. Nothing differed in the behaviour.

## Step 29: Recovery workflow UI
You learn how to guide users through corrective operations when safety guarantees are violated.

**Exercise:** Mark a replica as missing, verify media appears in recovery interface, execute recovery, verify replica restored and verified.

**Check question:** Why require explicit confirmation for recovery operations instead of auto-recovering?

**What was built:** `src/pam/replication/recovery_workflow.py` is the layer that ties the recovery screen to the two things that already do the work: `ReplicaRecovery` (which finds a healthy source and re-copies) and the job system (which runs work in the background with priorities and a persistent record). It holds the rules the screen depends on: recovery needs explicit confirmation; **a corrupted copy is never silently treated as healthy** — the restored bytes are re-hashed against the logical media's content hash and only an exact match returns the replica to `verified`; and recovery restores the two-copy rule and nothing else, never deleting anything else. Its `report()` shows only real trouble — an item appears when it has fewer than two verified independent copies — and every row carries what the user needs to decide: what is broken (corrupted or missing), where, how many verified copies are left, and which healthy copy would be used. Items with no healthy source at all are listed separately, because they cannot be fixed by recovering. `src/pam/ui/deletion/recovery_panel.py` is the screen: a tick-per-row table, an explicit Yes/No confirmation naming every broken path and every source, per-copy results ("restored and verified", "failed", "no source available"), and each item's recovery job with its progress. The work is recorded as **critical** priority jobs, because the archive is in trouble while it is outstanding. It sits as a fourth tab of the Deletion section, because it is the other half of the same story — that section removes originals that are safely copied elsewhere, and recovery puts back the copies that are not — and the two share one connection, so a restored copy immediately changes what the candidate list shows. Two things differed from the plan: the plan listed two files and the panel needed its own confirmation dialog (`RecoveryConfirmationDialog`), which is a small class inside the panel module rather than a separate file, since the plan's `confirmation_dialog.py` belongs to the deletion confirmation and mixing the two would have blurred two different decisions; and the panel needed a public `select_only()` so a caller could narrow the selection to a subset, which the target script needs because it shares one database with every other section. Nothing differed in the behaviour.

## Step 30: Catalogue generation workflow
You learn how to export filtered subsets of large datasets with derived artifacts like thumbnails.

**Exercise:** Filter archive to show only 2024 vacation photos, generate catalogue, verify only filtered items and their thumbnails are included.

**Check question:** Why track catalogue generation as a Normal priority job instead of Critical or High?

**What was built:** `src/pam/catalogue/generator.py` writes a catalogue: a `catalogue.json` index plus a `thumbnails/<media_id>.webp` file per item, with the media id in the filename so two items with the same original name cannot collide. The index holds the version, the time, and one entry per item — the filename, the content hash, the size, and the **effective** metadata (base plus the user's corrections), because a catalogue should record what the user believes. The original full-resolution media is *never* included: a catalogue is a representation, not a second archive, and the portable catalogue in Step 31 encrypts exactly this representation. A thumbnail that cannot be made is reported rather than hidden — the item is still listed with its metadata and the result says plainly that the thumbnail is missing — and no empty image is ever written, because a broken thumbnail looks real. The work is recorded as a **Normal** priority job with a progress count, so a catalogue of a large archive is visibly in progress rather than looking like a hang. `src/pam/ui/catalogue/filter_view.py` is the filter interface, deliberately the Archive section's own: the built-in classification (All / Images / Videos) and the same debounced quick-search box, because a user who has learned one should not have to learn another; an empty search restores the whole archive rather than showing nothing. `src/pam/ui/catalogue/panel.py` is the section: the filter, the chosen output folder, the Generate button, the per-item results table, and the job's state and progress. The Catalogue entry in the navigation is now enabled, so every section of the specification has a real implementation. Nothing differed from the plan.

## Step 31: Portable catalogue with password-based AES-256 encryption
You learn password-based encryption with key derivation and how to build self-contained portable artifacts.

**Exercise:** Generate encrypted portable catalogue, copy to different computer without PAM installed, unlock with password in standalone viewer.

**Check question:** Why use password-based encryption instead of key files for the portable catalogue?

**What was built:** `src/pam/catalogue/encryption.py` does the cryptography: a password becomes a key with **PBKDF2-HMAC-SHA256** (480,000 rounds by default), and the payload is encrypted with **AES-256-GCM**. GCM is *authenticated* as well as encrypted, so a package that has been tampered with fails to open rather than opening with garbage in it. Every package gets its own random salt and nonce, so the same password produces a different key and ciphertext every time — a stolen package cannot be attacked with a table of pre-computed keys. The salt and nonce live in a clear-text header (magic `PAMCAT01`, version, algorithm, iteration count, salt, nonce) because the reader needs them before it can derive anything; everything else is encrypted. The iteration count is *stored*, not assumed, so a package written by a future PAM with a higher count still opens. The wrong password and a tampered file raise the same error and neither says which — that difference would tell an attacker which half of a guess was right. `src/pam/catalogue/portable.py` builds and reads the package: a ZIP container holding a clear `catalogue.json` header and an encrypted `payload.pam` (itself a ZIP of the catalogue index and the thumbnails). The ZIP container is used because it is everywhere, and the encrypted payload means the contents are not readable by any ordinary unzip tool. The temporary unencrypted catalogue is deleted afterwards, so it is not left lying next to the encrypted one. The **original full-resolution media is never included** — a portable catalogue is a representation, and a package carrying the originals would be a second archive. `PortableCatalogueSession` gives **one unlock per session**: the password is used to open a package and is then forgotten; the session holds the *unlocked package*, not the secret, because keeping the password around would be one more thing to leak. `src/pam/catalogue/viewer.py` reads a package with **no dependency on PAM's database, the metadata layers, or the archive** — it depends on nothing but the file — which is what "independently of the main PAM installation" actually means, and the test suite proves it by running the viewer in a separate process. `src/pam/ui/catalogue/portable_panel.py` is the UI: a "Portable" tab beside the plain Catalogue, with the package path, the password entered twice, a strength hint, and an unlocked-catalogue browser showing each item's 128px WebP thumbnail and metadata. Nothing differed from the plan.

## Step 32: Settings panel with centralized persistence
You learn how to organize related settings coherently and persist changes immediately to avoid surprising users.

**Exercise:** Change thumbnail grid density to a custom value, restart application, verify setting persisted.

**Check question:** Why use XDG config directory instead of a database table for settings storage?

**What was built:** `src/pam/settings/models.py` holds the settings as **one dataclass** with **enum** values rather than bare strings: `Appearance` (System / Light / Dark), `GridDensity` (Adaptive / Compact / Comfortable), `NotificationLevel` (All / Important only / None) and `BatchCompletion` (Summary / Detailed / Nothing). The agreed defaults are written down in exactly one place — System, Adaptive, Important notifications only, Summary, and an automatic worker limit of **70%** of the machine's CPU threads. An enum is used because a bare string invites a typo, and a misspelled theme name silently does nothing; an enum simply refuses to hold a value that was never meant. The worker limit is `None` when it is automatic, so "the user chose no limit" and "the user chose 0" cannot be confused. `src/pam/settings/persistence.py` is the store: one JSON file, `settings.json`, in the XDG config directory. Every change is written **immediately** — not on exit, not on an Apply button — because a user who changes a preference and then closes the window has every reason to expect it to have stuck. A missing file (the normal first run), an unreadable file, and a value PAM does not recognise all fall back to the defaults rather than failing: a setting the user never chose is not an error. The quick-search field list keeps its own file, because the search code already reads it from there and moving it would break a working, tested path for no gain; the central store reads and writes it too, so the settings screen is still the one place the user goes. `src/pam/ui/settings/appearance.py` covers the appearance, the grid density and the worker limit; `notifications.py` covers the notification level and the batch completion; `batch.py` covers the batch completion and the quick-search fields. `src/pam/ui/settings/panel.py` is the settings screen itself, a tabbed panel with those three groups, and `SettingsDialog` wraps it for use from a button. The main window has a **Settings…** button in its toolbar, so the settings are **reachable from every section** — a user who has to hunt through the navigation for a preference will simply not change it. Nothing differed from the plan.

## Step 33: Main window navigation and section routing
You learn single-window navigation patterns with section persistence across restarts.

**Exercise:** Navigate to Storage section, restart application, verify Storage section is active on restart.

**Check question:** Why default to Archive section on first launch instead of remembering there's no previous section?

**What was built:** Two new files. `src/pam/ui/main_window_navigation.py` is the navigation list itself — a `QListWidget` with the six section names in the specification's order, each carrying its name in `Qt.UserRole` so the code never has to read the label back. A section that is not ready is listed but **greyed out and unselectable**, rather than hidden: a navigation that silently drops things looks broken rather than unfinished. The current section is marked by the item's **foreground colour** — the accent colour for the current one, the ordinary window colour for the rest. Colour alone is enough here, and deliberately so: painting a background onto a list item, or handing the item a temporary `QFont`, leaves Qt holding a brush or a font it can end up destroying twice, and in PySide6 that is a segfault at shutdown rather than an exception. `src/pam/ui/routing.py` holds the rules. `SectionRouter` owns the six pages and their order, and `NavigationState` remembers the last section in one small JSON file (`navigation.json`) in the XDG config directory — next to the settings rather than in the database, so rebuilding the database does not cost the user their place. A stored name that is not one of PAM's sections is **ignored** and the window opens on Archive, because the file can be hand-edited or left over from another version. The main window was refactored to use them: `window.nav`, `window.pages`, `window.select_section(name)`, `SECTIONS` and `READY_SECTIONS` all still work as before. The plan said "each section loads its UI on selection"; the implementation builds each page **once, up front**, and keeps it. The reason is a real Qt hazard: taking a widget back out of a `QStackedWidget`, or nesting a page that already has its own layout inside a container's layout, leaves Qt with a layout item it can destroy twice — which showed up as a segfault during shutdown, not as an error. Building the pages straight into the stack, in the specification's order, keeps the stack's row numbers matching the navigation's rows and avoids the hazard entirely. The stored section is restored after the window is built, and the *initial* choice of Archive is deliberately **not** saved, so starting up does not overwrite the section the user actually left on.

## Step 34: Job progress and log visibility
You learn how to make background work observable with parent-child relationships and detailed progress tracking.

**Exercise:** Start ingestion creating 50 child copy jobs, expand parent job in UI, verify individual child progress visible.

**Check question:** Why convert UTC timestamps to IST for display instead of storing IST directly?

**What was built:** Four new files under `src/pam/ui/jobs/`. `progress_view.py` is the tree of jobs: each row shows the job's name, its priority, its state, its progress, and when it started and finished. A parent job holds its children underneath it, and a parent is expanded by default so the shape of the work is visible at once — a batch of fifty files is more than anyone wants to read, so the children can be collapsed. The tree is built from the jobs themselves rather than from a flag: a job is a parent when its type says so, but a job that *has* children is shown with them whatever its type, because the children exist and hiding them would be a lie. Progress is shown only when it is known — a job with no total shows the raw count instead, because a progress bar stuck at zero for a job that is half done is worse than no bar. `log_view.py` holds the events and the readable log of the selected job, and it is where the **UTC-to-IST conversion** lives. The database always stores UTC; the conversion happens at the last possible moment, in one place, using `zoneinfo` and `Asia/Kolkata`. A timestamp stored in local time is wrong once the user travels, and DST would make it wrong twice a year; IST has no daylight saving, so a fixed +5:30 offset is used if the system has no timezone database at all. A timestamp that cannot be parsed is shown as it was stored rather than as an empty cell — when the user is working out what happened, something beats nothing. `panel.py` is the panel itself: the tree and the log side by side, and the **pause, resume and cancel** buttons. The rule behind those buttons is that they are enabled only where the operation is *safe*, and they are disabled rather than failing when pressed: pause is offered for a running job only (a pending job has not started, so there is nothing to interrupt; a finished job has no work left to hold up), resume for a paused job only, and cancel for anything that has not reached a terminal state. Cancel is **confirmed** with a dialog, because cancelling a long replication throws away work already done and the job may be halfway through writing a file. The list **auto-refreshes while jobs are active and stops when they are not** — a timer that ran forever would keep waking the machine for a list that cannot change, and one that never ran would leave a stale list. The selection survives a refresh, so the list updating does not throw away what the user was looking at. The monitor is reached from **every section** through a "Jobs…" button in the toolbar, the same way the settings are, and it is a dialog rather than a seventh navigation entry: the six sections are fixed by the specification, and the monitor is something the user reaches *from* them. The main window gained the button and an `open_jobs()` method.

## Step 35: Desktop notifications for important events
You learn selective notification patterns that inform without overwhelming.

**Exercise:** Complete High priority replication job, verify desktop notification appears, click notification action, verify relevant section opens.

**Check question:** Why notify only for important events instead of all job completions?

## Step 36: Application packaging and Linux Mint testing environment
You learn cross-distribution testing strategies and how to document environment assumptions clearly.

**Exercise:** Set up Linux Mint VM or container, install PAM and dependencies, run full ingestion workflow, document any Mint-specific issues.

**Check question:** Why test on Linux Mint specifically even though development happens on Arch?

## Step 37: Integration testing and acceptance validation
You learn end-to-end testing strategies that validate entire user workflows rather than isolated units.

**Exercise:** Write integration test that ingests media, replicates to two storage spaces, verifies copies, deletes source, and verifies tombstone created.

**Check question:** Why write integration tests that span multiple modules instead of only unit tests per module?

# Words to know

**Logical media**: The abstract representation of a photo or video identified by its content hash, independent of where physical copies exist

**Physical replica**: An actual file copy on a specific storage device

**Storage space**: A registered location that can hold replicas, such as a local hard drive partition or cloud provider account

**Verification**: The process of re-hashing a replica and comparing to the original content hash to confirm integrity

**Independence**: Two replicas are independent when they're on separate physical devices, not just different partitions of one device

**Base metadata**: Original metadata extracted from media file by tools like ExifTool

**Override metadata**: User corrections that take precedence over base metadata when displaying effective values

**Job checkpoint**: Progress snapshot that allows safe resumption after crash or restart

**Deletion eligibility**: The state where two verified independent replicas exist and source can safely be deleted

**Tombstone**: Minimal record of a deleted media item with ID, timestamp, and reason

**Tag group**: Temporary reusable search expression combining multiple tags with Boolean logic

**Portable catalogue**: Encrypted self-contained package with thumbnails and metadata usable independently of main PAM installation

**XDG Base Directory**: Linux standard specifying where applications store data, config, and cache files

**Modular monolith**: Architecture with clear module boundaries but deployed as a single application

**Lazy loading**: Strategy where expensive operations like thumbnail generation happen on demand rather than all at once

**Priority preemption**: Pausing or throttling lower-priority work when higher-priority work arrives, without forcibly terminating active operations

**Content-addressable storage**: System where content is identified by hash of its data rather than arbitrary names or locations

**Two-phase metadata**: Design pattern separating extracted base values from user corrections to preserve both

**Replica state machine**: The formal states and transitions a physical copy moves through from planned to verified or failed

**Internet bandwidth budget**: Global and per-provider limits on upload/download speeds with dynamic allocation between active consumers
