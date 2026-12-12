-- A saved search is a query the user kept for reuse. The query itself
-- is stored as JSON so the boolean structure survives a round trip
-- without being re-parsed from text.
CREATE TABLE saved_searches (
    id INTEGER PRIMARY KEY,
    saved_search_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    query_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX idx_saved_searches_name ON saved_searches (name COLLATE NOCASE);
