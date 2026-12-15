# PAM — development status and launch checklist

**Written at:** after Step 21 (advanced Search panel).

This is a working note, not user documentation. It records what has been built,
what is known to be unfinished, and what has to be done before the application is
worth launching as a real tool.

---

## 1. What is built and working

36 commits, 1365 automated tests, one step per commit. Each step below is
implemented, has its own tests, and is committed. Steps 1–35 of `PLAN.md` are
done; 2 remain.

| Step | Area | What it does | Where |
| --- | --- | --- | --- |
| 1 | Foundation | SQLite schema, migrations, XDG paths, logging | `src/pam/db/`, `src/pam/config.py` |
| 2 | Storage identity | Filesystem-UUID identity, physical-device grouping, mountinfo-based resolution | `src/pam/storage/` |
| 3 | Content hashing | SHA-256 logical media identity; duplicates are one item, many replicas | `src/pam/media/hasher.py` |
| 4 | Replica tracking | Physical copy state machine (`verified` is the only countable state) | `src/pam/replication/` |
| 5 | Metadata extraction | ExifTool / FFprobe extractors; failures are data, not exceptions | `src/pam/metadata/extractors/` |
| 6 | Metadata overrides | User corrections layered over extracted base values | `src/pam/metadata/overrides.py` |
| 7 | Job system | Persistent jobs, priorities, checkpoints, bounded thread pool | `src/pam/jobs/` |
| 8 | Safe job resumption | Crash recovery that reads the disk, not the job record | `src/pam/jobs/recovery.py` |
| 9 | Ingestion workflow | Review-before-commit; jobs are created only for accepted items | `src/pam/ingestion/` |
| 10 | Local replication | Atomic copies to selected spaces, then re-hash to `verified` | `src/pam/replication/local.py` |
| 11 | Deletion | Two-independent-verified-copies rule, re-checked at the moment of deletion, tombstones | `src/pam/deletion/` |
| 12 | Missing replicas | Disconnect detection; re-hash on reconnect before returning to `verified` | `src/pam/replication/reconciliation.py` |
| 13 | Corruption | Integrity scanner isolates corrupted replicas; recovery re-copies and re-verifies | `src/pam/integrity/`, `src/pam/replication/recovery.py` |
| 14 | Tags | Stable ids, case-insensitive unique names, assignments, autocomplete | `src/pam/tags/` |
| 15 | Tag suggestions | Metadata → tag candidates; proposals only, nothing is tagged until accepted | `src/pam/metadata/analyzers.py`, `src/pam/tags/suggestions.py` |
| 16 | Boolean filtering | AND (intersection) and OR (union), count available before fetching | `src/pam/tags/query.py`, `src/pam/tags/filtering.py` |
| 17 | Tag groups | Structured expressions, temporary/pinned groups, append-only history, dependency checks | `src/pam/tags/expressions.py`, `groups.py`, `history.py` |
| 18 | Thumbnails | Lazy generation, Pillow images, FFmpeg video first frames, XDG cache | `src/pam/thumbnails/` |
| 19 | Archive UI | Virtual thumbnail grid, Image/Video filters, conditional preview/bulk panel | `src/pam/ui/` |
| 20 | Quick search | Debounced text search over configurable metadata fields; the searched-field list is a setting | `src/pam/search/quick.py`, `src/pam/settings/search_fields.py` |
| 21 | Advanced search | Image-focused query builder: tag Boolean logic, ranges over date/size/resolution/duration, saved queries | `src/pam/search/advanced.py`, `src/pam/ui/search/` |
| 22 | Ingestion UI | Source selection, per-item Accept/Skip/Pending, bulk decisions, filter by state, commit accepted items | `src/pam/ui/ingestion/` |
| 23 | Optical media | Direct read first, `ddrescue` imaging fallback, per-origin file lists, unreadable portions reported | `src/pam/ingestion/optical.py`, `imaging.py`, `src/pam/ui/ingestion/optical_panel.py` |
| 24 | Extractor management | Enable/disable extractors, availability and install hints, re-extract selected media; PAM never installs packages | `src/pam/metadata/installation.py`, `src/pam/ui/ingestion/extractors_panel.py` |
| 25 | Storage management | Scan on entry, register/skip detected spaces, capacity and physical-disk grouping, per-space replica list with verification state | `src/pam/ui/storage/` |
| 26 | Cloud storage | Optional rclone integration: multiple providers, capacity where reported, per-provider bandwidth/concurrency limits, inventory, auto-upload; only a verified provider counts toward the two-copy rule | `src/pam/storage/cloud/`, `src/pam/ui/storage/cloud_view.py` |
| 27 | Bandwidth management | Adaptive global internet cap with a manual override, per-provider shares and concurrency, idle-allocation borrowing, usage measured from real transfers | `src/pam/jobs/bandwidth.py`, `src/pam/settings/bandwidth.py`, `src/pam/ui/settings/bandwidth_panel.py` |
| 28 | Deletion UI | Candidates with source path and verified-copy count, explicit per-item confirmation, per-file results, visible tombstones, one Yes/No for a reconnect batch | `src/pam/ui/deletion/` |
| 29 | Recovery UI | Broken/missing copies with their healthy source, confirmed recovery, restored copies re-hashed before counting, critical-priority jobs | `src/pam/replication/recovery_workflow.py`, `src/pam/ui/deletion/recovery_panel.py` |
| 30 | Catalogue generation | Filter the archive, generate a catalogue with the effective metadata and 128px WebP thumbnails, tracked as a Normal-priority job | `src/pam/catalogue/generator.py`, `src/pam/ui/catalogue/` |
| 31 | Portable catalogue | **No encrypted portable catalogue.** This is a confirmed v1 requirement | `src/pam/catalogue/{encryption,portable,viewer}.py`, `src/pam/ui/catalogue/portable_panel.py` |
| 32 | Settings panel | Centralised settings with the agreed defaults, persisted immediately, reachable from every section | `src/pam/settings/{models,persistence}.py`, `src/pam/ui/settings/` |
| 33 | Navigation and routing | Six sections in the specification's order, current section marked, each section's UI loaded and kept, last section remembered across restarts | `src/pam/ui/main_window_navigation.py`, `src/pam/ui/routing.py` |
| 34 | Job monitor | The job tree with parent/child jobs, priority, state and progress; the events and log of the selected job; pause, resume and confirmed cancel; timestamps shown in IST; reachable from every section | `src/pam/ui/jobs/` |
| 35 | Desktop notifications | Desktop notifications for the events that matter — High/Critical job completions, failures, needs-review, corruption, deletion completion, recovery results — with action buttons that open the relevant section; the *Notifications* setting decides how much PAM says | `src/pam/jobs/events.py`, `src/pam/ui/notifications.py` |

### The safety rules are the point

These are implemented and tested, and they are the parts that must not regress:

- A source is never deleted until **two verified copies on independent physical
  devices** exist. Same-disk partitions count as one device.
- The rule is **re-checked immediately before each delete**, never trusted from an
  earlier review.
- The only replica state that counts is `verified`. `copied_unverified`,
  `missing`, and `corrupted` never count.
- A replica on a disconnected space goes `missing` and stops counting.
- On reconnect, every missing replica is **re-hashed against the real bytes**.
  Only an exact match returns it to `verified`; a damaged file comes back
  `corrupted`.
- Copies are atomic (`.pam-partial` → `fsync` → rename) and never overwrite.
- Ingestion is review-before-commit: skipped and pending items are never
  candidates, and re-discovery never overwrites an earlier decision.
- Recovery reads the disk, not the job record. Destructive jobs are never
  replayed automatically.

### The one UI section that does not exist yet

**Archive**, **Search**, **Ingestion**, **Deletion**, **Catalogue** and
**Storage** are all built, every navigation entry is enabled, and the
centralised **Settings** screen is reachable from the toolbar in any of
them. What is missing is not a section but a *feature inside* one: a way
to *start* a replication from the UI.

---

## 2. What is *not* built yet

Steps 20–37 of `PLAN.md` were all open when this was first written; Steps
20–35 are now done. In rough order of how much they matter for a usable
application:

| Step | Missing piece | Consequence if you launch without it |
| --- | --- | --- |
| 36 | Packaging | No install script, no Mint test environment, no CI |
| 37 | Integration tests + report | No end-to-end acceptance suite |

### The one blocker for a real launch

**No way to get media onto a second disk from the UI.** The Deletion
section (Step 28), the Storage section (Step 25) and the Recovery tab
(Step 29) are all there now, so a lost copy can be restored from a healthy
one and a source can be removed once it is safely copied elsewhere — but
there is still no screen that *starts* a replication from the UI. Today the
only way to get media onto a second disk is the Python API or the
target-validation script.

The second blocker — no desktop notifications — is now **done** (Step 35).
A failed replication, a corrupted copy, a finished deletion and a finished
recovery all raise a desktop notification with a button that opens the
section the event came from, and the *Notifications* setting decides how
much PAM says.

---

## 3. Things to take care of before launching

### 3.1 External tools — check these on the target machine

PAM never installs system packages. It detects what is there and reports what is
missing, so this is a checklist for the **host**, not for PAM.

#### Python packages

These install from `pip` into the venv and are handled by
`./venv/bin/python -m pip install -e .`:

| Package | Minimum | Version verified here |
| --- | --- | --- |
| Python | 3.10 | 3.14.10 |
| PySide6 | 6.5 | 6.12.1 |
| Pillow | 10.0 | 13.0.0 |
| cryptography | 41.0 | 51.0.1 |
| pytest (dev extra) | 7.4 | 9.2.0 |

Note: Python 3.14 is newer than the project's stated floor of 3.10, and the
target is Mint, which ships an older Python. **Check that the Mint machine's
Python is 3.10 or newer**, and that PySide6 has a wheel for it.

#### System tools

Installed with the system package manager on the Mint machine, e.g.
`sudo apt install libimage-exiftool-perl` — *you* run that, not PAM. Never use
sudo from within PAM or its scripts.

| Tool | Needed for | Status on this dev machine |
| --- | --- | --- |
| `ffprobe` (9.1) | Video metadata | present |
| `ffmpeg` (9.1) | Video first-frame thumbnails | present |
| `exiftool` | **Image metadata — the main one** | **missing** |
| `rclone` | Cloud storage (Step 26) | **missing** |
| `ddrescue` | Optical-media imaging (Step 23) | **missing** |

**What happens without ExifTool:** images still ingest, hash, replicate and
thumbnail correctly. Only the *metadata* for images is missing, so quick search
and advanced search have nothing to match against for photos. Video metadata
still works through FFprobe. So ExifTool is not a blocker for testing
replication and deletion safety, but it is a blocker for testing search.

### 3.2 Two physical disks are required to test the safety rules

This is the single most important thing to arrange before a real launch.

The two-copy rule counts **distinct physical devices**. On this development
machine there is exactly one (`nvme0n1`), so the rule cannot be exercised on
real hardware — the unit tests prove it with an injected topology instead. On
the Mint target you need:

- At least **two distinct physical disks** (not two partitions of one disk).
- Both formatted **ext4** (the target platform; the dev box's NTFS and btrfs
  subvolumes are not representative).
- Enough free space for a full copy of the test archive on each.

`tests/target_validate.sh` expects `$DISK1` and `$DISK2` and will report
whether they are genuinely different devices. If it says they share a physical
device, the deletion section's results are meaningless.

### 3.3 The target validation script

```fish
bash tests/target_validate.sh
```

It is the acceptance gate for the hardware. It creates its own throwaway XDG
tree, so it does **not** touch your real `~/.local/share/pam`. Results land in
`tests/target-report/` (gitignored). The final report is copied back into
`tests/TARGET_REPORT.md`.

At the moment it has 35 substantive sections (plus a header and a result
summary), all passing here. It is expected to be run again on Mint after each
remaining step, and its sections are extended with every step.

### 3.4 Running the application as it stands

```fish
./venv/bin/python -m pam          # prepare the database, headless
./venv/bin/pam-gui                # open the window
```

The window opens on the Archive section — or on whichever section you were
last in, which is remembered in `~/.config/pam/navigation.json`. Every
navigation entry is now enabled — **Catalogue** included — and the
**Settings…** and **Jobs…** buttons in the toolbar open the centralised
settings screen and the job monitor from any section. Everything else in this
document applies to the *engine*; the GUI currently exposes browsing,
searching, ingestion review, deletion review, recovery, catalogue generation,
the portable catalogue, storage management and job monitoring.

### 3.5 Things to know about the code you may want to change

- **`Database.connect` collides with `QObject.connect`.** Any Qt widget that
  holds a `Database` must not call `self.database.connect()` — it resolves to
  Qt's signal method and raises a confusing `TypeError`. The Archive browser
  stores it as `self.db_connection`.
- **`LogicalMedia` has no `from_row`.** Use `MediaRepository._to_media(row)`.
- **The `content_hash` column is UNIQUE.** Identical content can never become
  two logical items, no matter how the code is written.
- **SQLite connections are per-thread.** Worker threads must use
  `Database.thread_connect()`.
- **`SCHEMA_VERSION` is 4.** Step 17 added migration
  `002_tag_group_history.sql`; Step 21 added `003_saved_searches.sql`; Step 26
  added `004_cloud_providers.sql`; the Step 1 migration tests now expect all
  four.
- **Settings live in `~/.config/pam/settings.json`**, written by
  `pam.settings.SettingsStore` on every change. The runtime configuration
  (`app_name`, `log_level`, `worker_thread_limit`) is a separate file,
  `~/.config/pam/runtime.json`, written by `AppConfig.save()`. The last
  active section lives in `~/.config/pam/navigation.json`, written by
  `pam.ui.routing.NavigationState`.
- **The section pages live straight in the `QStackedWidget`.** Do not take a
  page back out of the stack, and do not nest a page that already has its
  own layout inside a container's layout: either leaves Qt with a layout
  item it can destroy twice, which shows up as a segfault during shutdown
  rather than as an exception.
- **Job timestamps are stored in UTC and displayed in IST.** The conversion
  lives in `pam.ui.jobs.log_view.format_timestamp` and nowhere else, so
  there is exactly one place where it can go wrong. Use `zoneinfo` with
  `Asia/Kolkata`; IST has no daylight saving.

### 3.6 Running the tests

```fish
./venv/bin/pytest tests/ -q                          # 1365 tests
QT_QPA_PLATFORM=offscreen ./venv/bin/pytest tests/ -q # if Qt complains
```

The UI tests set `QT_QPA_PLATFORM=offscreen` themselves, so no display is
needed. `pytest` is in the `dev` extra.

---

## 4. Recommended order of work from here

1. **Steps 36–37** — packaging, Mint environment, and the acceptance suite.
   These should be done *last*, when the feature set has stopped moving.

---

## 5. Open decisions

The specification leaves some things as implementation-level open decisions.
These have been decided as noted; revisit them if the choices turn out wrong.

| Decision | Choice | Where |
| --- | --- | --- |
| `storage_id` vs `physical_device_id` | Filesystem UUID survives remounts; physical device drives independence. Never mix them | Step 2 |
| Metadata layering | Extracted base + user overrides, merged read-only; an override never rewrites the base | Steps 5–6 |
| Tag identity | Stable id survives renaming; name is unique and case-insensitive | Step 14 |
| Filter failure direction | AND with an unknown tag returns nothing rather than dropping it — failing toward too few results, not too many | Step 16 |
| Group expressions | Stored as structured data, never rewritten when a tag is deleted; the group is reported `broken` instead | Step 17 |
| Thumbnail failures | Reported as `unavailable`; no empty file is ever cached | Step 18 |
| Preview panel | Hidden with no selection; bulk panel for multiple selection | Step 19 |
| Quick search | Reads the *effective* metadata (base + overrides), not the raw base; the file's name is always searched; the field list is a setting, not a constant | Step 20 |
| Advanced search | Criteria combined with AND; a criterion that cannot be evaluated matches nothing rather than being dropped; ranges read the effective metadata; the tag condition reuses the Step 17 expression language | Step 21 |
| Tag deletion | Dependency report shown *before* deletion; the expression is left byte-for-byte intact | Step 17 |

---

## 6. Where to look

| File | What is in it |
| --- | --- |
| `PLAN.md` | The 37 steps and their status |
| `Learning.md` | Why each step was built the way it was, with a "What was built" entry per step |
| `AGENTS.md` | The rules an agent must follow when working in this repository |
| `PAM_Consolidated_Specification.md` | The source of truth |
| `tests/target_validate.sh` | The hardware acceptance gate |
| `tests/TARGET_REPORT.md` | Where the results from the Mint machine are collected |
