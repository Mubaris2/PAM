-- PAM initial schema: logical media, replicas, storage, metadata, tags, jobs, tombstones.

CREATE TABLE storage_spaces (
    id INTEGER PRIMARY KEY,
    storage_id TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    storage_type TEXT NOT NULL CHECK (storage_type IN ('local', 'cloud')),
    physical_device_id TEXT,
    mount_path TEXT,
    provider_name TEXT,
    total_bytes INTEGER,
    available_bytes INTEGER,
    is_available INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1)),
    is_selected INTEGER NOT NULL DEFAULT 0 CHECK (is_selected IN (0, 1)),
    is_verified INTEGER NOT NULL DEFAULT 0 CHECK (is_verified IN (0, 1)),
    registered_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_seen_at TEXT
);

CREATE INDEX idx_storage_spaces_device ON storage_spaces (physical_device_id);
CREATE INDEX idx_storage_spaces_type ON storage_spaces (storage_type);

CREATE TABLE logical_media (
    id INTEGER PRIMARY KEY,
    media_id TEXT NOT NULL UNIQUE,
    content_hash TEXT NOT NULL UNIQUE,
    content_hash_algorithm TEXT NOT NULL DEFAULT 'sha256',
    original_filename TEXT NOT NULL,
    original_source_path TEXT,
    media_type TEXT NOT NULL CHECK (media_type IN ('image', 'video', 'unsupported')),
    size_bytes INTEGER,
    ingested_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    deleted_at TEXT
);

CREATE INDEX idx_logical_media_type ON logical_media (media_type);
CREATE INDEX idx_logical_media_hash ON logical_media (content_hash);

CREATE TABLE replicas (
    id INTEGER PRIMARY KEY,
    media_id TEXT NOT NULL REFERENCES logical_media (media_id) ON DELETE CASCADE,
    storage_id TEXT NOT NULL REFERENCES storage_spaces (storage_id) ON DELETE CASCADE,
    replica_path TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'planned' CHECK (
        state IN ('planned', 'copying', 'copied_unverified', 'verified',
                  'missing', 'corrupted', 'failed')
    ),
    state_detail TEXT,
    verified_hash TEXT,
    verified_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (media_id, storage_id, replica_path)
);

CREATE INDEX idx_replicas_media ON replicas (media_id);
CREATE INDEX idx_replicas_storage ON replicas (storage_id);
CREATE INDEX idx_replicas_state ON replicas (state);

CREATE TABLE media_metadata (
    id INTEGER PRIMARY KEY,
    media_id TEXT NOT NULL REFERENCES logical_media (media_id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    field_value TEXT,
    value_type TEXT NOT NULL DEFAULT 'text',
    extractor_name TEXT,
    extracted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (media_id, field_name)
);

CREATE INDEX idx_media_metadata_field ON media_metadata (field_name);

CREATE TABLE metadata_overrides (
    id INTEGER PRIMARY KEY,
    media_id TEXT NOT NULL REFERENCES logical_media (media_id) ON DELETE CASCADE,
    field_name TEXT NOT NULL,
    field_value TEXT,
    value_type TEXT NOT NULL DEFAULT 'text',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (media_id, field_name)
);

CREATE TABLE tags (
    id INTEGER PRIMARY KEY,
    tag_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE tag_assignments (
    id INTEGER PRIMARY KEY,
    media_id TEXT NOT NULL REFERENCES logical_media (media_id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES tags (tag_id) ON DELETE CASCADE,
    assignment_type TEXT NOT NULL DEFAULT 'manual' CHECK (
        assignment_type IN ('manual', 'automatic')
    ),
    assigned_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (media_id, tag_id)
);

CREATE INDEX idx_tag_assignments_tag ON tag_assignments (tag_id);

CREATE TABLE tag_groups (
    id INTEGER PRIMARY KEY,
    group_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    expression_json TEXT NOT NULL,
    is_pinned INTEGER NOT NULL DEFAULT 0 CHECK (is_pinned IN (0, 1)),
    is_temporary INTEGER NOT NULL DEFAULT 1 CHECK (is_temporary IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_used_at TEXT
);

CREATE TABLE tag_group_dependencies (
    id INTEGER PRIMARY KEY,
    group_id TEXT NOT NULL REFERENCES tag_groups (group_id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES tags (tag_id) ON DELETE CASCADE,
    UNIQUE (group_id, tag_id)
);

CREATE TABLE tag_group_history (
    id INTEGER PRIMARY KEY,
    expression_json TEXT NOT NULL,
    display_text TEXT NOT NULL,
    used_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE jobs (
    id INTEGER PRIMARY KEY,
    job_id TEXT NOT NULL UNIQUE,
    parent_job_id TEXT REFERENCES jobs (job_id) ON DELETE CASCADE,
    job_type TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'normal' CHECK (
        priority IN ('critical', 'high', 'normal', 'low')
    ),
    state TEXT NOT NULL DEFAULT 'pending' CHECK (
        state IN ('pending', 'running', 'paused', 'succeeded', 'failed',
                  'cancelled', 'needs_review')
    ),
    job_config TEXT NOT NULL DEFAULT '{}',
    checkpoint_data TEXT NOT NULL DEFAULT '{}',
    progress_current INTEGER NOT NULL DEFAULT 0,
    progress_total INTEGER NOT NULL DEFAULT 0,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX idx_jobs_state ON jobs (state);
CREATE INDEX idx_jobs_priority ON jobs (priority);
CREATE INDEX idx_jobs_parent ON jobs (parent_job_id);

CREATE TABLE job_events (
    id INTEGER PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs (job_id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    event_data TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX idx_job_events_job ON job_events (job_id);

CREATE TABLE tombstones (
    id INTEGER PRIMARY KEY,
    media_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    original_filename TEXT,
    original_source_path TEXT,
    reason TEXT NOT NULL,
    deleted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX idx_tombstones_media ON tombstones (media_id);

CREATE TABLE ingestion_sources (
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL UNIQUE,
    source_path TEXT NOT NULL,
    source_type TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE ingestion_items (
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES ingestion_sources (source_id) ON DELETE CASCADE,
    media_id TEXT REFERENCES logical_media (media_id) ON DELETE SET NULL,
    file_path TEXT NOT NULL,
    inclusion_state TEXT NOT NULL DEFAULT 'pending' CHECK (
        inclusion_state IN ('accept', 'skip', 'pending')
    ),
    content_hash TEXT,
    discovered_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    reviewed_at TEXT,
    UNIQUE (source_id, file_path)
);

CREATE INDEX idx_ingestion_items_state ON ingestion_items (inclusion_state);
