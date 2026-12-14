# PAM (Personal Archive Manager)
Desktop application for preserving and organizing personal photo/video archives with strong safety guarantees.

## Stack
- **Python 3.10+ / PySide6**: Qt6 desktop UI, mature ecosystem for media/DB/threading
- **SQLite**: embedded database for metadata and state
- **ExifTool / FFprobe**: image and video metadata extraction (external tools)
- **Pillow**: image processing and thumbnails
- **rclone**: multi-provider cloud adapter
- **SHA-256**: content hashing for integrity verification

## Structure
- `src/pam/`: `config.py` (XDG paths/settings), `logging_config.py` (rotating logs)
- `src/pam/db/`: Schema, numbered migrations (WAL + FKs on)
- `src/pam/storage/`: Discovery, registration, device identity. `discovery.py` = injectable `DeviceResolver` (sysfs/mountinfo); `local.py` = registry + `count_independent_verified()`
- `src/pam/media/` content hashing + logical media (`hasher.py`, `models.py`, `filenames.py`, `repository.py`); `src/pam/replication/` replica state machine (`state_machine.py`), `Replica`/`VerificationResult` (`models.py`), re-hash check (`verifier.py`), persistence + `IndependenceCounter` (`repository.py`), atomic copy (`copier.py`) + local replication to selected spaces (`local.py`), storage disconnect/reconnect (`reconciliation.py`), re-copy from a healthy source (`recovery.py`); `src/pam/integrity/` (`scanner.py` = re-hash scan, isolate corrupted replicas)
- `src/pam/metadata/` extractor registry (`registry.py`), `models.py` (field typing + datetime normalisation), `store.py` (base layer in `media_metadata`), `overrides.py` (user layer in `metadata_overrides`), `merge.py` (`MetadataMerger` effective view), `extractors/{exiftool,ffprobe}.py`, `analyzers.py` = metadata → tag candidates, `installation.py` = external-tool package hints per distribution + enabled-state store + `ReExtractor`; `src/pam/tags/` tags (`models.py` = stable ids + names, `repository.py` = assignments/groups, `autocomplete.py` = prefix suggestions, `suggestions.py` = automatic suggestions + review, `query.py` + `filtering.py` = AND/OR boolean filtering, `expressions.py` = structured tag expressions, `groups.py` = temporary/pinned groups + dependency checks, `history.py` = append-only usage history)
- `src/pam/search/`, `src/pam/deletion/` (`eligibility.py` = the two-copy rule, `workflow.py` = confirmation-gated deletion + tombstones, `reconnect.py` = ONE Yes/No prompt for the reconnected batch)
- `src/pam/ingestion/` review-before-commit workflow: `models.py` (InclusionState), `discovery.py` (read-only walk + removable device by UUID), `workflow.py` (decisions + ingestion jobs), `imaging.py` (ddrescue imaging + image extraction), `optical.py` (optical detection, direct read then imaging fallback)
- `src/pam/jobs/` persistent job system: `models.py` (Priority, JobState, worker limit), `checkpoint.py`, `scheduler.py` (only writer of `jobs`), `worker.py` (thread pool + `JobContext`), `reconciliation.py` (`Reconciler`, checks the filesystem), `recovery.py` (`RecoveryManager`, applies decisions)
- `src/pam/catalogue/`, `src/pam/thumbnails/` (`cache.py` = keyed files in XDG cache, `generator.py` = Pillow images + FFmpeg video first frame, `service.py` = on-demand generation + Low-priority jobs), `src/pam/ui/` (`main_window.py` = six sections in order, unbuilt ones disabled not hidden; `archive/` = `thumbnail_grid.py` virtual grid, `browser.py` controller + Image/Video filter + quick search, `preview_panel.py` conditional right panel, `quick_search.py` = debounced search box, `search_fields_panel.py` = which fields are searchable; `search/` = `panel.py` advanced Search section, `query_builder.py` = tag condition + range rows + saved queries; `ingestion/` = `panel.py` review-before-commit section, `source_selector.py` directory/removable source, `review_grid.py` per-item Accept/Skip/Pending table, `optical_panel.py` optical tab: direct read, ddrescue imaging fallback, progress, per-origin file lists, `extractors_panel.py` extractor tab: enable/disable, availability, install hints, re-extract selected; `storage/` = `panel.py` Storage section (scan on entry, register/skip, replica counts), `discovery_view.py` detected devices/partitions with capacity + physical disk, `replica_view.py` per-space replicas with verification state)
- `src/pam/search/` (`quick.py` = text match over effective metadata + tags, all-words by default; `advanced.py` = query builder engine: tag expression + ranges over date/size/resolution/duration, combined with AND, saved queries in `saved_searches`), `src/pam/settings/` (`search_fields.py` = the searchable-field setting in `~/.config/pam/search_fields.json`; the filename is always searched)
- `tests/`: pytest suite; `tests/target_validate.sh` runs on real Mint hardware
- `docs/STATUS_AND_LAUNCH_CHECKLIST.md`: what is built, what is missing, and what to check before launching

## Commands
- **Setup**: `python -m venv venv && ./venv/bin/python -m pip install -e .`
- **Run**: `./venv/bin/python -m pam` (prepare DB, headless) · **GUI window**: `./venv/bin/pam-gui` or `./venv/bin/python -c "from pam.__main__ import gui; gui()"`
- **Test**: `./venv/bin/pytest tests/`  ·  **Migrate**: `./venv/bin/python -m pam.db.migrate`

## Workflow
- **Planner** writes PLAN.md outlining implementation steps.
- **Builder** implements one step at a time, commits after each step completion.
- **Tester** writes integration tests in `tests/` and reports results in `tests/REPORT.md`.
- Never change decisions in PLAN.md without asking the user first.
- Target platform is Linux Mint with ext4; develop on Arch but test regularly on Mint.

## Project notes
- **Safety first**: never delete a source before two verified independent replicas exist; same-disk partitions never count as independent. Use `count_independent_verified()`.
- **Two identities per space**: `storage_id` (filesystem UUID) survives remounts; `physical_device_id` drives independence. Never mix them.
- **Resolve mounts via mountinfo**: btrfs subvolumes and autofs need `/proc/self/mountinfo`, not `lsblk` mountpoints.
- **Conservative recovery**: after a crash verify filesystem state before resuming; never assume an interrupted operation finished.
- **Recovery reads the disk, not the job record**: a job's own state proves nothing. Only a content-hash match can mark work done. Destructive jobs are never replayed automatically — `needs_review` + a reason. Recovery must stay idempotent.
- **Separate logical from physical**: one logical media item, many physical replicas. `content_hash` is UNIQUE, so duplicate content can never become two items.
- **Ingestion is review-before-commit**: discovery is read-only, states are accept/skip/pending, and jobs are created only for accepted items. Re-discovery never overwrites an earlier decision. Skipped items are never deletion candidates.
- **Hash safely**: `hashes_match()` is False when either hash is missing; an unknown hash is never verification evidence.
- **An absent disk is not a copy**: a disconnected space's replicas go `missing` and stop counting. On reconnect every missing replica is re-hashed against the real bytes — only an exact match returns it to `verified`, a damaged file comes back `corrupted`. Reconnect-triggered deletion gets ONE Yes/No prompt for the whole batch, not one per file.
- **Corruption is isolated, not counted**: the integrity scanner re-hashes verified replicas; a hash mismatch moves the replica to `corrupted`, which stops it counting toward the two-copy rule. Recovery re-copies from a verified replica (or the original source), needs explicit confirmation, and re-hashes the result before calling it `verified`.
- **Tags have two identities**: the tag id is stable and survives renaming, the name is unique (case-insensitive) and is what the user types. Assignments point at the id, so a rename never breaks them. Bulk assignment reports only genuinely new assignments, and the people-related grouping is worded "family and friends".
- **Suggestions are proposals, never actions**: analyzers only produce candidates, using the merged (corrected) metadata. Nothing is tagged until the user accepts; accepted suggestions are stored as `automatic` assignments so they stay distinguishable from hand-applied tags. An unparseable date suggests no year — never guess one.
- **Filtering fails toward too few results, not too many**: in AND mode an unknown tag name empties the query rather than being dropped, because dropping it would widen a filter the user did not ask for. In OR mode a missing name is harmless, so it is only reported. Soft-deleted media never matches.
- **Quick search reads the effective metadata**: base + user overrides, never the raw base — a corrected value is the one the user believes, so it is the one a search must match. Matching is case-insensitive substring; every word must appear by default; the file's own name is always searched; the searched-field list is a setting in the config directory, not a constant.
- **Advanced search combines criteria with AND**: a tag condition (the Step 17 expression language, so a saved tag group drops straight in) plus ranges over date, file size, resolution and duration. A criterion that cannot be evaluated — a deleted tag, a field the archive does not have — matches nothing rather than being dropped, so the query never widens behind the user's back. Ranges read the effective metadata, so a corrected date is the date that is searched.
- **Deleting a tag never edits a group's expression**: the expression is the truth and stays byte-for-byte as it was; the group is reported `broken` and the user is shown a `DependencyReport` *before* anything is deleted. Silently rewriting it would change what the group means.
- **Group history is append-only** and records the expression, not the outcome — what matched would go stale as soon as a tag was applied somewhere.
- **Replica states**: only `verified` counts; `copied_unverified` means copied but not re-hashed yet. Illegal transitions raise `InvalidTransition`; transitions read the stored row, never a stale object.
- **Copies are atomic**: bytes go to `<name>.pam-partial`, get `fsync`ed, and only then get renamed into place. An interrupted copy can never look finished, and an existing destination is never overwritten (the filename is made unique instead).
- **Deletion needs two verified independent copies**: count distinct independence keys, not replicas — two partitions of one disk are one key. Never count an unverified, unavailable or unregistered space. Re-check the rule immediately before each delete, never trust an earlier review. Skip and pending ingestion items are never candidates, and a path inside `PAM/Media` is a managed replica, not an original.
- **Base + override metadata**: preserve original extracted values when users correct fields.
- **Thumbnails are lazy and disposable**: made only when asked for, cached in `~/.cache/pam/thumbnails` keyed by media id + size, aspect ratio preserved and never cropped, smaller images never upscaled. A source is a verified replica on an available space, else the original path; a `missing`/`corrupted` replica is not a source. An unreadable file is reported as `unavailable` and **no empty file is ever cached** — a broken entry looks real. Jobs are Low priority so thumbnails never delay replication, ingestion, or deletion.
- **The right panel follows the selection**: no selection hides the panel entirely (no placeholder — there is nothing to preview), one selection shows the preview, several show bulk actions instead of pretending there is one item. The panel is never left visible showing stale content. The preview shows *effective* metadata (base + user overrides), and a corrected field is labelled as corrected.
- **The grid renders only what is visible**: virtual scrolling, two rows of overscan, and the scroll handler is coalesced through a 120 ms timer so a fast scroll does not queue thumbnail jobs for items that were never seen.
- **UTC internally, IST display**: convert only for display. **Worker limit**: ~70% of CPU threads by default; may need per-operation tuning.
- **Modular extractors**: ExifTool/FFprobe are external. Check availability, never auto-install. **Portable catalogue is v1**: encrypted, 128px WebP thumbnails.
- **Extractor failures are data, not exceptions**: an unavailable tool returns status `unavailable` and stores nothing, so previously extracted base values survive. `normalise_datetime()` never invents a timestamp it cannot parse. The external tools are checked but never installed — an absent tool is reported, not fetched.
- **Optical media are read cheaply first**: a healthy disc is copied directly; imaging with `ddrescue` is the fallback for a damaged one. The two origins are kept apart in the report (direct files, image-recovered files, unreadable portions) so a user knows a photo was rescued rather than copied.
- **Two metadata layers**: `media_metadata` = extracted base, `metadata_overrides` = user corrections. An override never rewrites the base; `MetadataMerger` is read-only, so re-extraction can never lose a correction. Empty override value = deliberate clear, not deletion.
- **XDG dirs**: `~/.local/share/pam/` data, `~/.config/pam/` config, `~/.cache/pam/` cache. **Cloud is optional**: local workflows must work with no cloud configured.
- **Job priorities**: Critical recovery, High ingest/replicate/delete, Normal metadata/catalogue, Low thumbnails/indexing.
- **Job config vs checkpoint**: `job_config` = stable intent, `checkpoint_data` = mutable progress. Never mix them. An unreadable checkpoint means *no progress*, never "skip ahead".
- **SQLite is per-thread**: a connection belongs to the thread that made it. Worker threads use `Database.thread_connect()`; `JobScheduler(connection, connection_factory=...)`.
- **Never format or wipe**: discovery never formats, mounts, or writes to a disk.
- **Storage is discovered on entry, not continuously**: the Storage section scans when the user arrives and when Scan is pressed, never on a timer. Registering a space marks it verified only if it is actually writable; a space whose mount point is gone is marked unavailable, so its copies stop counting.
