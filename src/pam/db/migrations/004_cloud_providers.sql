-- Cloud providers and their verification state.
--
-- The provider *list* is a setting (it lives in the config directory,
-- because it mirrors rclone's own configuration), but the verification
-- state is a fact about the archive's safety and lives in the database:
-- a provider that has not been checked must not be able to become
-- "verified" by editing a file.
CREATE TABLE cloud_providers (
    id INTEGER PRIMARY KEY,
    provider_name TEXT NOT NULL UNIQUE,
    backend_type TEXT,
    state TEXT NOT NULL DEFAULT 'unknown' CHECK (
        state IN ('unknown', 'unreachable', 'connected', 'verified')
    ),
    detail TEXT,
    total_bytes INTEGER,
    free_bytes INTEGER,
    auto_upload INTEGER NOT NULL DEFAULT 0 CHECK (auto_upload IN (0, 1)),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX idx_cloud_providers_state ON cloud_providers (state);
