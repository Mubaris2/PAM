-- Tag group history needs a stable id of its own so an entry can be
-- referred to and de-duplicated without relying on the row number.
ALTER TABLE tag_group_history ADD COLUMN history_id TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_tag_group_history_id
    ON tag_group_history (history_id)
    WHERE history_id IS NOT NULL;

-- A pinned group is one the user wants to keep around. Temporary groups
-- are the default; a group becomes permanent by being pinned.
ALTER TABLE tag_groups ADD COLUMN is_pinned_at TEXT;
