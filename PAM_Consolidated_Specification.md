# Personal Archive Manager (PAM)

## Consolidated Project Specification and Handoff

**Document status:** Consolidated specification after design discussions
through 10 December 2026\
**Purpose:** Single source of truth for PAM v1, proposed implementation
choices, future roadmap, deferred scope, historical decisions, and
unresolved implementation details.

> **Status terminology** - **Confirmed** --- explicitly agreed by the
> user. - **V1 requirement** --- required in the first usable release. -
> **Proposed** --- a suggested technology or implementation direction,
> not a binding decision. - **Open decision** --- must be resolved
> during detailed implementation/design. - **Deferred** ---
> intentionally outside v1. - **Rejected/superseded** --- an earlier
> direction that must not be treated as current.

------------------------------------------------------------------------

# 1. Product overview

## 1.1 Purpose

Personal Archive Manager (PAM) is a native desktop application for
preserving, organizing, managing, and retrieving a personal collection
of photographs and videos accumulated over many years.

The archive may contain media from: - Current and previous computers. -
External hard drives and removable storage. - USB drives and other
imported directories. - CD/DVD optical media. - Other storage devices
added over time. - Optional cloud storage providers.

The application should make the archive understandable and searchable
without requiring the user to maintain a complicated folder hierarchy.
Tags and metadata are the primary organization and discovery mechanisms.

PAM must treat preservation and integrity as core responsibilities. A
successful copy is not merely a completed transfer: it must be verified,
associated with a known storage location, and represented accurately in
the catalogue.

## 1.2 Design principles

1.  **Preserve originals until safe deletion is explicitly authorized.**
2.  **Separate logical media identity from physical copies.**
3.  **Verify copies before counting them as replicas.**
4.  **Do not let an unavailable device masquerade as a healthy
    replica.**
5.  **Keep local archive operation independent of cloud availability.**
6.  **Make destructive operations explicit and conservative.**
7.  **Use metadata and tags rather than requiring a rigid folder
    taxonomy.**
8.  **Keep the system modular so storage providers, extractors, and
    processing tools can evolve.**
9.  **Make long-running work observable, resumable where safe, and
    recoverable after crashes.**
10. **Never silently format, overwrite, or delete user media.**

## 1.3 Initial environment and constraints

  -----------------------------------------------------------------------
  Item                                Current scope
  ----------------------------------- -----------------------------------
  Initial application                 Native desktop application

  Initial OS                          Linux Mint

  Initial filesystem                  ext4 is acceptable and supported
                                      for the Linux Mint-specific v1

  Existing archive                    More than 50 GB, currently
                                      scattered

  Initial computer                    Laptop with 256 GB SSD

  Additional local storage            Another in-house laptop with a 1 TB
                                      HDD

  Media types                         Photos and videos

  Initial processing                  Whole-file operations

  Cloud                               Optional

  Future hosting                      Home server is a possible later
                                      direction
  -----------------------------------------------------------------------

The filesystem and operating-system assumptions above describe the
initial supported environment, not a permanent restriction on future
platforms.

## 1.4 Media scope and exclusions

**V1 media scope:** photographs and videos.

PAM may encounter unsupported files while scanning/importing. Such files
may be retained or represented as unsupported archive items where
appropriate, but they are not automatically brought into the photo/video
metadata and preview pipeline.

The following are not v1 document-management features: - Text PDF
extraction and indexing. - OCR. - General document search and document
management.

Image-containing PDFs were mentioned as a possible edge case, but no
general PDF processing requirement was finalized. Do not silently expand
v1 into a document-management system.

------------------------------------------------------------------------

# 2. V1 scope at a glance

The v1 application includes:

-   Native desktop application for the initial Linux Mint environment.
-   Archive browsing with thumbnails and lazy loading.
-   Image and Video classifications.
-   One main Media directory in the archive layout.
-   Metadata extraction and editable metadata.
-   Base metadata plus user overrides.
-   Manual tagging and automatic tag suggestions.
-   Tag autocomplete and tag IDs.
-   AND/OR Boolean tag filtering.
-   Temporary tag groups, history, and pinning.
-   General quick search and advanced image-focused Search panel.
-   Directory, removable-media, and optical-media ingestion.
-   Metadata extractor management.
-   Direct optical extraction with imaging fallback.
-   Local storage registration and replication.
-   Optional cloud-provider integration and storage inventory.
-   Per-replica verification and integrity tracking.
-   Conservative deletion and recovery workflows.
-   Persistent jobs, progress, logs, retry, pause/cancel where safe, and
    crash recovery.
-   Job priorities and resource/bandwidth allocation.
-   Catalogue generation.
-   **Portable catalogue (v1 requirement).**
-   Centralized settings.
-   Explicit success/failure reporting for consequential operations.

------------------------------------------------------------------------

# 3. Storage architecture and replication

## 3.1 Core storage model

PAM uses **whole-file replication**, not HDFS-style block storage.

A logical media item represents the content in the archive. Multiple
physical copies of that content may exist on different storage spaces.
The logical item and each physical replica must be represented
separately.

Duplicate content is treated as **one logical media item with multiple
physical replicas**, rather than creating multiple archive entries for
identical content.

The design should distinguish: - Logical media identity. - Content
identity/hash. - Original/import source. - Storage space or storage
node. - Physical replica path. - Replica verification and health state.

A content hash can support duplicate detection and integrity
verification. SHA-256 was proposed for this purpose; see the proposed
technology section.

## 3.2 Storage-space policy

The final policy is:

1.  PAM is usable with at least **one available storage space**.
2.  All selected local storage spaces are replication targets.
3.  Cloud storage is optional.
4.  The user chooses which storage spaces are registered/selected.
5.  A local storage space that is selected for replication should
    receive the relevant archive media.
6.  Source deletion requires at least **two verified, independent
    copies**.
7.  The two copies may be:
    -   On two separate physical local HDDs; or
    -   On one physical local HDD and one verified cloud storage space.
8.  Separate partitions on the same physical HDD do **not** count as
    independent storage spaces.
9.  A cloud provider that has not been verified must not count towards
    the two-copy deletion requirement.
10. If the minimum two-copy rule would be violated, PAM must not permit
    source deletion.

A single storage space is sufficient for ordinary PAM operation, but it
is not sufficient to authorize deletion of the original source.

## 3.3 Local storage

-   Users can add or avoid registering detected storage spaces.
-   New storage discovery/scanning should occur when the user enters the
    **Storage** subsection, rather than continuously in the background.
-   The application must distinguish a storage device from a partition
    on that device for independence calculations.
-   A device that is disconnected or unavailable must not be represented
    as an available, verified replica.
-   Storage identity should remain stable across mount-path changes
    where possible.
-   ext4 is acceptable for the initial Linux Mint environment.
-   PAM must never automatically format a disk or partition.
-   Formatting, if ever supported as a separate operation, must require
    explicit user action and confirmation; it is not part of normal
    storage registration.

## 3.4 Cloud storage

Cloud is optional and must not be required for basic local operation.

The design should allow: - Multiple cloud providers. - User-added
provider access. - Display of available storage/capacity where the
provider exposes it. - Provider limitations and capabilities to be
shown. - Automatic upload when supported and configured. - At minimum,
an inventory showing which media exists at which provider when automatic
upload is unavailable. - Provider-specific upload/download concurrency
and bandwidth limits. - Verification of a provider/storage space before
its copies count towards deletion eligibility.

Cloud encryption is deferred beyond v1.

## 3.5 Storage scans and health

The earlier discussions accepted manual or scheduled scans as possible
mechanisms. Exact scheduling defaults and scan policies remain
implementation-level decisions.

The application should be able to identify: - Newly available storage. -
Missing/disconnected storage. - Missing replicas. - Failed or incomplete
copies. - Corrupted content. - Unverified provider state.

A scan must not silently convert an unknown or unavailable state into a
healthy state.

## 3.6 Replica lifecycle

A replica should move through meaningful states, such as: - Planned/not
yet copied. - Copying. - Copied but not yet verified. - Verified. -
Missing/unavailable. - Corrupted. - Failed.

The exact state names and transition schema are implementation-level
decisions. The invariant is that **only a verified, available,
independent copy counts towards the two-copy source-deletion rule**.

------------------------------------------------------------------------

# 4. Ingestion

## 4.1 Sources

V1 ingestion should support: - Directory imports. - External drives and
removable storage. - USB/pendrive sources. - CD/DVD optical media.

Bulk ingestion is required.

## 4.2 Ingestion workflow

The intended high-level workflow is:

1.  User selects a source or directory.
2.  PAM discovers candidate media.
3.  PAM extracts available metadata.
4.  User reviews per-item information and inclusion state.
5.  User can apply bulk decisions.
6.  Accepted items enter the archive/replication workflow.
7.  Copies are created in selected storage spaces.
8.  Copies are verified.
9.  Catalogue and metadata state are updated.
10. Deletion eligibility is evaluated separately; source deletion is
    never an automatic side effect of merely starting an import.

Metadata is created/extracted during ingestion.

## 4.3 Per-item inclusion states

The ingestion UI needs clear per-item decisions: - **Accept** ---
include the item in the ingestion workflow. - **Skip** --- intentionally
exclude it; the original remains at its source. - **Pending** --- leave
it for later review.

Bulk Accept and Skip operations should be available.

Skipped items must not become eligible for source deletion.

The user should be able to re-include or re-extract previously excluded
files. At minimum, the interface must allow filtering excluded items so
that they can be found and reconsidered.

## 4.4 Metadata extractors

Metadata extraction should be modular rather than hardwired into one
monolithic implementation.

The user should be able to: - See which extractors are available. -
Install an extractor if it is missing, where installation can be
supported. - Enable or disable individual extractors. - Choose relevant
extractor options where exposed. - Re-extract metadata for selected
items.

The exact extractor registry, installation permissions, and
configuration UI are implementation-level decisions.

## 4.5 Optical media

Optical-media ingestion is supported in v1.

Preferred workflow: 1. Attempt direct extraction/copy from the CD/DVD.
2. If direct extraction fails or is unreliable, use disk imaging as a
fallback. 3. `ddrescue` was discussed as the imaging/recovery tool for
this fallback.

The application should preserve the distinction between: - Direct
extraction results. - Image creation/recovery results. - Files
successfully recovered from an image. - Unrecovered or unreadable
portions.

The exact optical-media UI and retry policy remain implementation
details.

------------------------------------------------------------------------

# 5. Metadata model

## 5.1 Metadata extraction and preservation

-   Metadata is extracted during ingestion.
-   Original metadata should be retained.
-   User corrections must be possible throughout the application, not
    only during initial import.
-   Re-extraction must be possible.
-   The original media ID must be retained.

## 5.2 Base metadata and overrides

A hybrid model was accepted: - A base/extracted metadata layer. - A user
override layer for corrections.

The application should not indiscriminately overwrite original extracted
metadata when the user corrects a field.

The effective metadata presented to the user should respect the override
when one exists, while preserving the underlying extracted value.

The exact precedence rules for every metadata field, conflict
resolution, and schema versioning remain implementation-level decisions.

## 5.3 Filename collisions

When filenames collide, use a simple distinguishing suffix, such as a
numeric suffix or unique identifier. Do not rely on filenames as the
sole identity of a media item.

The original ID remains stable even if a displayed or stored filename
needs disambiguation.

------------------------------------------------------------------------

# 6. Tags and classification

## 6.1 Built-in classifications

The archive has: - One main **Media** directory. - Built-in **Image**
and **Video** classifications.

Tags are the primary flexible organization mechanism; the user should
not need to construct a deep folder hierarchy to organize the
collection.

## 6.2 Tag assignment

Both are supported: - Manual tag assignment. - Automatic tag
assignment/suggestions.

Automatic tags should not remove the user's ability to review or correct
them.

Tags are stored in the database and have: - A stable tag ID. - A tag
name.

Tag autocomplete should be available while the user types.

Avoid duplicate tag identities/names through appropriate validation.

Use the wording **"family and friends"** where the UI refers to that
people-related grouping, rather than a generic "people" label.

## 6.3 Boolean filtering

Filtering must support both: - AND / intersection. - OR / union.

The user wants more complex combinations to be represented through
temporary tag groups rather than forcing all logic into a simple flat
tag picker.

## 6.4 Temporary tag groups

Requirements: - Groups can represent union and intersection
combinations. - Groups can be temporary/reusable. - The group
definition/expression should be visible and understandable. - Group
history is retained. - Groups can be pinned. - Deleting a tag must
inspect dependent groups. - The user must be prompted about dependent
groups before the tag is deleted. - Dependency handling should be
immutable once established; deletion must not silently rewrite dependent
expressions.

Exact expression syntax, history-retention policy, and group persistence
schema remain implementation-level decisions.

## 6.5 Related but separate functionality

Similar-media cleanup was discussed as a separate operation from
ordinary duplicate handling. It must not be conflated with the core rule
that identical content is one logical media item with multiple replicas.

Face recognition is deferred to v2.

------------------------------------------------------------------------

# 7. Search

PAM has two distinct search experiences.

## 7.1 Archive quick search

The Archive quick search is a general text-oriented search across
configurable fields.

The user clarified that the searchable fields should be configurable
through settings. This means the user can decide which text/metadata
fields participate in the general quick search.

Quick search should not be confused with the advanced Search panel.

## 7.2 Search panel

The dedicated Search panel is: - Image-focused. - Intended for more
complex queries. - Able to combine Boolean tag logic. - Able to use
ranges.

The exact set of supported range fields and the detailed query-builder
UI remain implementation-level decisions.

------------------------------------------------------------------------

# 8. Deletion, integrity, and recovery

## 8.1 Core safety policy

Deletion is conservative and must never happen merely because a copy
operation was attempted.

The source remains untouched until: - Required copies have been
created. - Those copies have been verified. - The independence
requirement is satisfied. - The user has explicitly approved deletion.

## 8.2 Initial source deletion

After copy success and verification, PAM should present a list of source
files that are eligible for deletion.

The user can review the candidates and explicitly confirm the deletion
operation.

Deletion is a separate stage from ingestion/replication.

## 8.3 Missing copies and reconnection

If a storage device is unavailable and PAM later detects missing
copies: - Do not immediately delete anything. - Re-evaluate the media
after the relevant storage reconnects. - Present one Yes/No confirmation
for the proposed deletion operation when appropriate. - Do not proceed
if the two-independent-verified-copy rule would be violated.

The user explicitly preferred one clear confirmation rather than
repeated prompts for every individual file in this reconnect scenario.

## 8.4 Corruption

When corruption is detected: - Obtain explicit confirmation where a
consequential corruption action is required. - Mark the item/replica as
corrupted. - Isolate it from normal use. - Offer recovery. - Do not
silently treat corrupted content as healthy.

## 8.5 Recovery and complete deletion

When replicas are missing or damaged, the user should be able to choose
the appropriate recovery or complete-deletion path.

The recovery design must preserve the distinction between: - A missing
copy. - A corrupted copy. - A recoverable source. - A verified healthy
replica.

## 8.6 Tombstones and deletion history

The agreed approach is a **minimal tombstone**, not an elaborate
deletion-history subsystem.

Deletion and recovery operations must produce explicit success/failure
outcomes.

The tombstone should be sufficient for the agreed minimal
tracking/reconciliation purpose. Exact fields, retention, and purge
semantics are open implementation decisions.

## 8.7 Deletion invariants

1.  Never delete a source before successful verified copies exist.
2.  Never count two partitions on one physical HDD as two independent
    copies.
3.  Never count an unverified cloud copy.
4.  Never delete if fewer than two verified independent copies would
    remain.
5.  Skipped ingestion items are not deletion candidates.
6.  An unavailable device is not a verified available copy.
7.  Destructive operations require explicit authorization.
8.  Report success or failure explicitly.

------------------------------------------------------------------------

# 9. Catalogue

## 9.1 Catalogue generation

Catalogue generation is a dedicated v1 feature.

The user should be able to: - Filter the archive. - Generate a catalogue
through a dedicated action/button. - Use the catalogue to represent the
archive independently of the live browsing view.

Exact export formats, incremental update behavior, and catalogue
regeneration policy remain implementation-level decisions unless
separately finalized during implementation.

## 9.2 Portable catalogue --- V1 requirement

The portable catalogue is explicitly part of v1, not merely a future
idea.

Confirmed design details: - It is intended to be portable. - It includes
128 px WebP thumbnails. - It is encrypted. - It is unlocked using one
password per session by default. - It should allow the catalogue to be
carried/used independently of the primary PAM installation.

The portable catalogue should not be confused with copying the original
media itself. It is a portable catalogue representation; the exact
metadata fields, package layout, encryption algorithm, password
derivation, update/synchronization behavior, and offline interaction
capabilities remain implementation-level open decisions unless
explicitly finalized later.

Do not downgrade this feature to post-v1.

------------------------------------------------------------------------

# 10. User interface

## 10.1 Main navigation

The main sections, in the agreed order, are:

1.  Archive
2.  Search
3.  Ingestion
4.  Deletion
5.  Catalogue
6.  Storage

## 10.2 Archive

-   Thumbnail-based browsing.
-   Lazy loading.
-   Built-in Image and Video classifications.
-   One main Media directory in the archive structure.
-   Selection controls the right-side preview.

## 10.3 Preview panel

The right-side preview is conditional: - No selection: hide the preview
panel. - Single selection: show the selected item's preview. - Multiple
selection: show an appropriate details/bulk-actions panel rather than
pretending there is one single preview.

The precise multi-selection interaction and available bulk actions
remain implementation details.

## 10.4 Search

The Search section provides the advanced image-focused search described
in Section 7.

## 10.5 Ingestion

The Ingestion section contains: - Directory/source import. - Per-item
inclusion state. - Metadata review. - Extractor management/options. -
Optical-media extraction and imaging fallback.

## 10.6 Deletion

The Deletion section contains: - Deletion setup/policies. - Pending
deletion candidates/requests. - Relevant cleanup and recovery state.

## 10.7 Catalogue

The Catalogue section supports: - Filtering. - Catalogue generation. -
Portable catalogue functionality.

## 10.8 Storage

The Storage section supports: - Viewing registered storage spaces. -
Discovering available storage when entering this subsection. - Adding or
avoiding detected storage spaces. - Local and cloud storage
management. - Provider capacity/limitations where available. - Replica
and verification visibility.

------------------------------------------------------------------------

# 11. Settings

The following settings decisions were collected:

  Setting                  Agreed behavior
  ------------------------ -------------------------
  Appearance               System
  Thumbnail grid density   Adaptive
  Desktop notifications    Important notifications
  Batch completion         Summary
  Settings persistence     Centralized

The user also wants quick-search fields to be configurable through
settings.

Additional settings should be grouped coherently rather than scattered
across unrelated screens.

Exact settings schema, migration behavior, and defaults for unconfirmed
options remain implementation-level decisions.

------------------------------------------------------------------------

# 12. Application architecture

## 12.1 Architectural direction

The accepted direction is a **modular monolith** for v1.

The application should be divided into modules with clear
responsibilities, rather than starting with microservices or a
distributed architecture.

Major logical areas include: - Desktop UI. - Application/service
layer. - Archive/media catalogue. - Metadata and extractor management. -
Tagging and search. - Ingestion. - Storage adapters. - Replication and
verification. - Deletion and recovery. - Job scheduling/execution. -
Catalogue export/portable catalogue. - Settings and configuration.

## 12.2 File-level storage, not HDFS blocks

The HDFS analogy is conceptual: multiple storage spaces, replication,
and integrity awareness.

PAM does **not** need HDFS-style block splitting/distributed block
storage for v1. It uses whole-file replication.

## 12.3 Physical files and database

Physical media files remain ordinary files in user-controlled storage
spaces. The database tracks logical media, metadata, replicas, storage
identities, jobs, and related state.

The database must not become the only representation of whether a
physical copy exists. Storage reality must be reconciled with recorded
state.

## 12.4 Worker and subprocess model

The architecture discussion accepted: - A thread pool for concurrent
work. - External subprocesses for tools that need their own process. -
Centralized repositories/data-access responsibilities. -
Device-dependent worker limits. - A worker limit configured to
approximately 70% of available threads.

The 70% thread limit was accepted as the initial worker-limit policy;
exact CPU/I/O-specific tuning can be refined during implementation.

## 12.5 Linux application data locations

The design direction is to use standard Linux locations for: -
Application data. - Configuration. - Cache.

Exact directory names and migration rules should be specified during
implementation.

------------------------------------------------------------------------

# 13. Job management and scheduling

Long-running operations must be represented as persistent jobs rather
than invisible background work.

## 13.1 Job model

The job system should support: - Persistent parent/child jobs. -
Per-file operations within bulk jobs. - Progress and status
visibility. - Logs/events. - Retry. - Pause and cancel where safe. -
Crash reconciliation. - Resumption of safe operations. - Operation-aware
recovery.

A parent job can coordinate a batch while child jobs represent
individual media operations.

## 13.2 Job configuration and checkpoints

The design distinguishes two kinds of information:

**`job_config`** - Stable intent and settings for the job. - Describes
what the job is meant to do. - Should not be used as mutable execution
progress.

**`checkpoint_data`** - Execution progress and recovery state. - Used to
resume or reconcile an interrupted operation safely.

This separation was accepted conceptually. Exact fields and schemas
remain open.

## 13.3 Crash recovery

After an application crash or restart: - Reconcile persistent job state
with actual filesystem/storage state. - Resume operations that are safe
to resume. - Do not assume that a recorded in-progress operation
completed. - Verify the outcome before marking a copy successful. - Do
not blindly replay destructive operations. - Destructive recovery
requires confirmation where applicable.

## 13.4 Priority hierarchy --- confirmed

  Priority       Operations
  -------------- --------------------------------------------------
  **Critical**   Recovery and consistency
  **High**       Ingestion, replication and deletion
  **Normal**     Metadata extraction and catalogue generation
  **Low**        Thumbnails, indexing and routine integrity scans

These four levels are confirmed.

## 13.5 Priority preemption

The user accepted safe priority preemption: - Do not forcibly terminate
an active operation merely because a higher-priority job arrives. -
Lower-priority work may be checkpointed and paused, or throttled, where
safe. - Higher-priority work receives the next available resources. -
Priority transitions should be logged. - The system should not claim
that an operation is safely preemptible unless its implementation
supports a valid checkpoint/recovery boundary.

## 13.6 Worker limits and concurrency

The worker limit is device-dependent and initially configured to
approximately 70% of available threads.

Concurrency should be bounded to avoid exhausting the machine or making
the desktop unusable.

Exact per-operation worker counts, queue policy, and dynamic CPU/I/O
adaptation remain implementation-level decisions.

## 13.7 Internet bandwidth and provider limits

The later optimization discussion accepted:

1.  An adaptive global internet budget.
2.  Manual override of the global budget.
3.  Per-provider upload/download bandwidth allocations.
4.  Per-provider concurrency limits.
5.  Dynamic borrowing of unused provider allocations while respecting
    the global cap.
6.  Safe handling when a provider is offline or throttled.

Provider-specific concurrency and bandwidth limits must coexist with the
global internet limit.

## 13.8 Time handling

Final decision: - Store/handle internal timestamps in **UTC**. - Display
time to the user in **IST**.

This supersedes the earlier UST-only direction.

## 13.9 Open job-system details

The following are intentionally not finalized: - Attempt-count semantics
and exactly when an attempt is incremented. - Which fields may be
nullable. - JSON schema/versioning. - How unknown progress is
represented. - Database constraints and indexes. - Terminal timestamp
semantics. - Exact job-event structure. - Exact dependency
representation. - Operation-record schema. - Detailed scheduling and
recovery transition rules.

These must remain explicitly marked as implementation-level open
decisions.

------------------------------------------------------------------------

# 14. Proposed technology choices (not finalized)

The following stack was discussed as a plausible implementation
direction. The user explicitly chose to keep these as **proposed
choices**, not confirmed requirements.

  -----------------------------------------------------------------------
  Area                    Proposed technology     Status
  ----------------------- ----------------------- -----------------------
  Language                Python                  Proposed

  Desktop UI              PySide6                 Proposed

  Database                SQLite                  Proposed

  General metadata        ExifTool                Proposed
  extraction                                      

  Video metadata          FFprobe                 Proposed

  Image                   Pillow                  Proposed
  processing/thumbnails                           

  Hashing/integrity       SHA-256                 Proposed

  Cloud                   rclone                  Proposed
  adapter/integration                             

  Optical-media recovery  ddrescue                Discussed tool choice;
  imaging                                         implementation details
                                                  to validate
  -----------------------------------------------------------------------

These choices should be evaluated against actual v1 requirements during
implementation. Do not present them as irrevocable architectural
decisions.

------------------------------------------------------------------------

# 15. Future roadmap and deferred features

## 15.1 Explicitly deferred

  -----------------------------------------------------------------------
  Feature                             Status
  ----------------------------------- -----------------------------------
  Face recognition                    Deferred to v2

  Cloud encryption                    Deferred beyond v1

  Home-server deployment/support      Future expansion

  HDFS-style block storage            Not part of v1; whole-file
                                      replication is the chosen model

  Text-PDF indexing and OCR           Excluded from v1

  General document management         Excluded from v1
  -----------------------------------------------------------------------

## 15.2 Future enhancements discussed

Potential future work includes: - Additional cloud-provider integrations
and capabilities. - More advanced cloud automation. - Home-server
support. - Expanded platform/filesystem support. - More advanced
recovery and integrity workflows. - Catalogue size estimation. - More
advanced portable-catalogue management and synchronization. -
Similar-media cleanup improvements. - Face recognition in v2.

These are roadmap ideas, not promises that every item must be
implemented immediately after v1.

## 15.3 Cloud encryption

Cloud encryption is intentionally deferred. The v1 specification should
not imply that cloud uploads are end-to-end encrypted by PAM unless a
later implementation decision explicitly adds that capability.

## 15.4 Portable catalogue

Portable catalogue is **not deferred**. It is a v1 requirement. Only its
detailed format, encryption implementation, and advanced synchronization
behavior remain open.

------------------------------------------------------------------------

# 16. Rejected, superseded, and clarified directions

This section prevents old alternatives from reappearing as current
requirements.

  -----------------------------------------------------------------------
  Earlier direction or ambiguity      Current authoritative
                                      interpretation
  ----------------------------------- -----------------------------------
  Require two storage spaces for all  PAM can operate with one storage
  PAM operation                       space; two independent verified
                                      copies are required before source
                                      deletion

  Two partitions count as two copies  They do not; separate physical HDDs
                                      count independently

  Cloud is mandatory                  Cloud is optional

  Duplicate content creates duplicate One logical media item with
  archive entries                     multiple replicas

  HDFS-like block replication         Whole-file replication

  Continuously scan for newly         Discover/scan for new storage when
  connected storage                   the user enters Storage subsection

  Delete source immediately after     Copy and verify first, then
  import/copy                         separately present deletion
                                      candidates

  Treat attempted copy as successful  Only verified copies count
  replica                             

  Overwrite extracted metadata when   Preserve base metadata and store
  user edits                          overrides

  Use folders as the primary          Prefer tags and metadata
  organization system                 

  Use a large                         Minimal tombstone
  deletion-history/tombstone system   

  Portable catalogue as a later       Portable catalogue is required in
  feature                             v1

  UST-only date/time direction        Superseded by UTC internally, IST
                                      display

  Finalize a specific programming     Stack remains proposed
  stack now                           

  Resume every interrupted operation  Reconcile state and resume only
  blindly                             when safe; destructive recovery
                                      requires confirmation
  -----------------------------------------------------------------------

------------------------------------------------------------------------

# 17. Implementation-level open decisions

The following items are intentionally left unresolved. They should be
decided during detailed design/implementation and not silently filled
with assumptions.

## 17.1 Database and data model

-   Exact schema and relationships.
-   Exact logical media identity and content-hash uniqueness policy.
-   Exact storage-node identity mechanism.
-   Exact replica state machine and transition constraints.
-   Metadata field schema and override precedence for all fields.
-   Tag-group expression grammar and serialization.
-   Group-history retention.
-   Tombstone fields and retention.
-   Portable catalogue schema and package format.

## 17.2 Jobs and recovery

-   Attempt-count semantics.
-   Nullable fields.
-   JSON schema versioning.
-   Unknown-progress representation.
-   Database constraints and indexes.
-   Terminal timestamp semantics.
-   Job-event schema.
-   Job dependency schema.
-   Operation-record schema.
-   Exact retry policy by operation.
-   Exact checkpoint boundaries for each operation.
-   Scheduling fairness and queue ordering.
-   Which operations can safely pause, cancel, or resume.

## 17.3 Storage and cloud

-   Exact storage discovery mechanism.
-   Stable device identity implementation.
-   Provider verification protocol.
-   Cloud provider adapter contracts.
-   Provider-specific retry/backoff behavior.
-   Exact bandwidth measurement/allocation policy.
-   Handling of provider quota changes and API limitations.
-   Exact replica reconciliation schedule.

## 17.4 Ingestion and metadata

-   Exact supported image/video formats.
-   Extractor registry and installation mechanism.
-   Exact metadata field precedence rules.
-   Exact re-extraction conflict behavior.
-   Optical-media interface and imaging recovery workflow.
-   Handling of partially readable media.
-   Exact filename collision convention.

## 17.5 Search and UI

-   Exact quick-search field configuration.
-   Exact advanced range fields.
-   Tag-group expression editor details.
-   Multi-selection details panel and bulk actions.
-   Thumbnail cache policy and eviction.
-   Exact settings layout and persistence schema.

## 17.6 Portable catalogue

The feature is required in v1, but these details remain open: - Exact
package/container format. - Encryption algorithm and key derivation. -
Password validation and recovery policy. - Catalogue metadata fields. -
Whether the catalogue is read-only or supports edits. - Update and
synchronization workflow. - Behavior when the referenced original media
is unavailable. - Portability guarantees across supported platforms.

------------------------------------------------------------------------

# 18. V1 acceptance criteria

V1 should not be considered complete merely because the UI launches. At
minimum, the following behaviors must work correctly.

## 18.1 Archive and metadata

-   Import photos and videos.
-   Extract metadata.
-   Preserve original metadata.
-   Allow user overrides.
-   Retain stable media IDs.
-   Display thumbnails lazily.
-   Browse Image and Video classifications.

## 18.2 Tags and search

-   Create and manage tags.
-   Support manual and automatic tag assignment.
-   Provide autocomplete.
-   Support AND and OR filtering.
-   Support temporary groups, history, and pinning.
-   Warn about dependent groups before tag deletion.
-   Provide configurable general quick search.
-   Provide advanced image-focused search with Boolean logic and ranges.

## 18.3 Storage and replication

-   Register storage spaces.
-   Replicate to all selected local storage spaces.
-   Support optional cloud storage inventory/integration.
-   Track physical replicas separately.
-   Verify copies.
-   Distinguish unavailable, missing, failed, and corrupted copies.
-   Treat physical disks---not partitions---as independent storage
    spaces.

## 18.4 Deletion and recovery

-   Present deletion candidates separately after successful verified
    copies.
-   Enforce two verified independent copies before source deletion.
-   Never count unverified cloud copies.
-   Reconcile missing copies after reconnection.
-   Provide the agreed single Yes/No confirmation for
    reconnect-triggered deletion.
-   Isolate corrupted content and offer recovery.
-   Report explicit success/failure.
-   Maintain minimal tombstone information.

## 18.5 Ingestion

-   Support directories and removable media.
-   Support bulk ingestion.
-   Support Accept, Skip, and Pending states.
-   Allow previously excluded items to be found and reconsidered.
-   Support extractor enable/disable and availability handling.
-   Support direct optical extraction and imaging fallback.

## 18.6 Jobs

-   Persist jobs.
-   Represent parent/child work.
-   Track progress and events.
-   Support safe retry, pause, and cancel.
-   Reconcile jobs after crashes.
-   Resume only safe operations.
-   Enforce the confirmed priority hierarchy.
-   Respect worker and internet/provider limits.
-   Store internal timestamps in UTC and display them in IST.

## 18.7 Catalogue and portable catalogue

-   Generate catalogues from filters.
-   Produce a portable catalogue.
-   Include 128 px WebP thumbnails.
-   Encrypt the portable catalogue.
-   Unlock once per session by default.

## 18.8 UI and settings

-   Provide the six agreed navigation sections in order.
-   Show the right-side preview only when appropriate.
-   Use the agreed settings defaults.
-   Keep settings centrally persisted.

------------------------------------------------------------------------

# 19. Suggested implementation sequence

This is implementation guidance, not a new product requirement.

1.  Establish project structure, configuration, database migrations, and
    logging.
2.  Implement storage-space registration and logical media/replica
    records.
3.  Implement ingestion discovery and metadata extraction.
4.  Implement verified local replication.
5.  Implement archive browsing, thumbnails, and preview.
6.  Implement tags, groups, and search.
7.  Implement deletion eligibility, confirmation, and recovery.
8.  Implement persistent job scheduling, checkpointing, and crash
    reconciliation.
9.  Implement optical-media workflow.
10. Implement cloud adapters, provider inventory, and
    bandwidth/concurrency controls.
11. Implement catalogue generation and portable catalogue encryption.
12. Complete settings, UI polish, and acceptance testing.

The exact sequence may change to accommodate dependencies, but storage
identity, media identity, and job/recovery foundations should be
designed carefully before large-scale ingestion is relied upon.

------------------------------------------------------------------------

# 20. Source-of-truth rules for future implementation discussions

1.  This document is the consolidated project handoff.
2.  Items explicitly marked Confirmed or V1 requirement must not be
    changed without a new user decision.
3.  Proposed technology choices are not binding.
4.  Open implementation decisions must be discussed or explicitly
    chosen; they must not be silently treated as confirmed.
5.  Deferred features must not accidentally expand v1 scope.
6.  When a later decision supersedes an earlier one, update the
    authoritative section and the historical clarification table.
7.  Preserve the storage/deletion safety invariants even if
    implementation details change.
8.  Keep logical media identity, physical replicas, source files, and
    catalogue entries conceptually distinct.
9.  Do not sacrifice data safety for convenience or apparent job
    progress.
10. The portable catalogue is a v1 requirement.

------------------------------------------------------------------------

# Appendix A --- Compact decision register

  ----------------------------------------------------------------------------
  Topic                   Authoritative decision       Status
  ----------------------- ---------------------------- -----------------------
  Initial platform        Native desktop, Linux Mint   Confirmed
                          first                        

  Filesystem              ext4 acceptable for initial  Confirmed
                          environment                  

  Media scope             Photos and videos            Confirmed

  Archive layout          One main Media directory;    Confirmed
                          Image/Video classifications  

  Storage model           Whole-file replication       Confirmed

  Minimum operation       One storage space            Confirmed
  storage                                              

  Local replication       All selected local storage   Confirmed
                          spaces                       

  Cloud                   Optional; multiple providers Confirmed
                          in design                    

  Source deletion         Two verified independent     Confirmed
                          copies                       

  Independence            Separate physical HDDs       Confirmed
                          count; partitions do not     

  Duplicate content       One logical media item,      Confirmed
                          multiple replicas            

  Metadata                Extracted base plus user     Confirmed
                          overrides                    

  Media ID                Retain original ID           Confirmed

  Filename collision      Numeric suffix or unique     Confirmed
                          identifier                   

  Tags                    Manual and automatic         Confirmed
                          suggestions                  

  Tag identity            Tag ID and tag name          Confirmed

  Tag filtering           AND and OR                   Confirmed

  Tag groups              Temporary groups, history,   Confirmed
                          pinning                      

  Search                  Configurable quick search    Confirmed
                          plus advanced image search   

  Ingestion               Directories, removable       Confirmed
                          media, optical media         

  Optical fallback        Direct extraction, then      Confirmed
                          imaging fallback             

  Extractors              Modular, enable/disable,     Confirmed direction
                          install if missing where     
                          possible                     

  Thumbnail               128 px initial thumbnail     Confirmed

  Portable thumbnail      128 px WebP                  Confirmed

  Deletion history        Minimal tombstone            Confirmed

  Corruption              Mark, isolate, offer         Confirmed
                          recovery                     

  UI sections             Archive, Search, Ingestion,  Confirmed
                          Deletion, Catalogue, Storage 

  Preview                 Conditional right-side       Confirmed
                          preview                      

  Settings                System appearance, adaptive  Confirmed
                          density, important           
                          notifications, batch summary 

  Architecture            Modular monolith             Confirmed

  Concurrency             Thread pool plus             Confirmed direction
                          subprocesses where needed    

  Worker limit            Device-dependent, about 70%  Confirmed
                          of threads                   

  Job priorities          Critical / High / Normal /   Confirmed
                          Low as specified             

  Preemption              Safe                         Confirmed
                          checkpoint/pause/throttle;   
                          no forced termination        

  Internet limits         Global budget plus           Confirmed
                          per-provider limits and      
                          borrowing                    

  Time                    UTC internally, IST display  Confirmed

  Portable catalogue      Encrypted, one password per  V1 requirement
                          session                      

  Programming stack       Python/PySide6/SQLite etc.   Proposed

  Job schema details      Several fields/semantics     Open
                          unresolved                   

  Face recognition        v2                           Deferred

  Cloud encryption        Later                        Deferred

  Home server             Future                       Deferred

  Text-PDF/OCR            Not v1                       Excluded
  ----------------------------------------------------------------------------

------------------------------------------------------------------------

**End of consolidated PAM specification.**
